from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.src.api.dependencies.rbac import UserContext, build_table_rbac_filter
from backend.src.core.config import settings
from backend.src.models.ai_embeddings import CatalogTableEmbedding
from backend.src.models.catalog import (
    CatalogColumn,
    CatalogTable,
    ClassificationLevel,
    DatabaseSchema,
    LifecycleStatus,
)
from backend.src.models.connections import DatabaseConnection
from backend.src.models.rbac import PermissionAction
from backend.src.services.ai.ollama_service import OllamaServiceError

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[\w\u0600-\u06FF]+", re.UNICODE)


def _enum_str(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value or "")


def build_table_document(
    table: CatalogTable,
    columns: Sequence[CatalogColumn],
    database_name: str,
    schema_name: str,
) -> str:
    """
    Builds a rich, structured metadata document for a catalog table and its active columns,
    including FK references, classification levels, and descriptions.
    """
    approved_desc = (table.approved_description or "").strip()
    source_desc = (table.source_description or "").strip()
    desc_parts: List[str] = []
    if approved_desc:
        desc_parts.append(f"Approved: {approved_desc}")
    if source_desc and source_desc != approved_desc:
        desc_parts.append(f"Source: {source_desc}")
    description_line = " | ".join(desc_parts) if desc_parts else "N/A"

    lines: List[str] = [
        f"Database: {database_name}",
        f"Schema: {schema_name}",
        f"Table: {table.name}",
        f"Type: {_enum_str(table.table_type)}",
        f"Owner: {table.owner or 'N/A'}",
        f"Row Count: {table.row_count_estimate}",
        f"Description: {description_line}",
        "Columns:",
    ]

    active_cols = sorted(
        [c for c in columns if c.status != LifecycleStatus.DELETED],
        key=lambda c: c.ordinal_position,
    )

    if not active_cols:
        lines.append("- (no active columns)")
    else:
        for col in active_cols:
            flags: List[str] = []
            if col.is_primary_key:
                flags.append("PK")
            if col.is_foreign_key:
                if col.referenced_table and col.referenced_column:
                    flags.append(f"FK -> {col.referenced_table}.{col.referenced_column}")
                elif col.referenced_table:
                    flags.append(f"FK -> {col.referenced_table}")
                else:
                    flags.append("FK")

            classification = _enum_str(col.classification_level) or ClassificationLevel.INTERNAL.value
            flags.append(f"Classification: {classification}")

            col_desc = (col.approved_description or col.source_description or "").strip()
            col_type = col.raw_data_type or col.data_type
            flag_str = f" [{', '.join(flags)}]"
            desc_suffix = f" | Description: {col_desc}" if col_desc else ""
            lines.append(f"- {col.name} ({col_type}){flag_str}{desc_suffix}")

    return "\n".join(lines)


def _extract_embedding_vector(payload: Any) -> List[float]:
    """Parses embedding vector from Ollama /api/embed or /api/embeddings JSON responses."""
    if not isinstance(payload, dict):
        raise OllamaServiceError("پاسخ بردارسازی (Embedding) از سرویس Ollama نامعتبر است.", status_code=502)

    raw_vec: Any = None
    embeddings = payload.get("embeddings")
    if isinstance(embeddings, list) and embeddings and isinstance(embeddings[0], list):
        raw_vec = embeddings[0]
    elif isinstance(payload.get("embedding"), list):
        raw_vec = payload.get("embedding")

    if not isinstance(raw_vec, list) or not raw_vec:
        raise OllamaServiceError("سرویس Ollama بردار معتبری بازنگرداند.", status_code=502)

    return [float(v) for v in raw_vec]


async def embed_text(text: str) -> List[float]:
    """
    Calls Ollama POST {OLLAMA_BASE_URL}/api/embed (falling back to /api/embeddings on 404)
    using settings.OLLAMA_EMBED_MODEL.
    """
    base_url = settings.OLLAMA_BASE_URL.rstrip("/")
    model = settings.OLLAMA_EMBED_MODEL
    timeout = settings.OLLAMA_TIMEOUT_SECONDS

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                f"{base_url}/api/embed",
                json={"model": model, "input": text},
            )
            if resp.status_code == 404:
                resp = await client.post(
                    f"{base_url}/api/embeddings",
                    json={"model": model, "prompt": text},
                )
            resp.raise_for_status()
            return _extract_embedding_vector(resp.json())
    except OllamaServiceError:
        raise
    except httpx.ConnectError as exc:
        raise OllamaServiceError(
            f"سرویس هوش مصنوعی محلی (Ollama) در آدرس {base_url} در دسترس نیست.",
            status_code=503,
        ) from exc
    except httpx.TimeoutException as exc:
        raise OllamaServiceError(
            f"پاسخ بردارسازی Ollama پس از {timeout} ثانیه به پایان نرسید (Timeout).",
            status_code=504,
        ) from exc
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code if exc.response is not None else 502
        if status_code == 404:
            raise OllamaServiceError(
                f"مدل بردارسازی «{model}» در Ollama یافت نشد. لطفاً دستور `ollama pull {model}` را اجرا کنید.",
                status_code=503,
            ) from exc
        raise OllamaServiceError(
            f"خطا در بردارسازی متادیتا از Ollama (کد {status_code}).",
            status_code=502,
        ) from exc
    except Exception as exc:
        raise OllamaServiceError(
            f"خطای غیرمنتظره در بردارسازی متادیتا: {exc}",
            status_code=502,
        ) from exc


async def index_connection_tables(
    session: AsyncSession,
    connection_id: Optional[uuid.UUID] = None,
) -> Dict[str, int]:
    """
    Indexes all active tables (or tables of a specific connection_id), skipping tables
    whose SHA-256 content_hash and model_name have not changed.
    """
    stmt = (
        select(
            CatalogTable,
            DatabaseSchema.name.label("schema_name"),
            DatabaseConnection.database_name.label("database_name"),
        )
        .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
        .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
        .where(CatalogTable.status != LifecycleStatus.DELETED)
        .options(selectinload(CatalogTable.columns))
    )
    if connection_id is not None:
        stmt = stmt.where(DatabaseSchema.connection_id == connection_id)

    res = await session.execute(stmt)
    rows = res.all()

    if not rows:
        return {"indexed": 0, "skipped": 0, "total": 0}

    table_ids = [row[0].id for row in rows]
    existing_res = await session.execute(
        select(CatalogTableEmbedding).where(CatalogTableEmbedding.table_id.in_(table_ids))
    )
    existing_map: Dict[uuid.UUID, CatalogTableEmbedding] = {
        emb.table_id: emb for emb in existing_res.scalars().all()
    }

    indexed = 0
    skipped = 0
    model_name = settings.OLLAMA_EMBED_MODEL
    now_utc = datetime.now(timezone.utc)

    for table, schema_name, database_name in rows:
        doc_text = build_table_document(
            table=table,
            columns=table.columns,
            database_name=database_name,
            schema_name=schema_name,
        )
        content_hash = hashlib.sha256(doc_text.encode("utf-8")).hexdigest()
        existing = existing_map.get(table.id)

        if existing is not None and existing.content_hash == content_hash and existing.model_name == model_name:
            skipped += 1
            continue

        vector = await embed_text(doc_text)
        if existing is not None:
            existing.content_hash = content_hash
            existing.document_text = doc_text
            existing.embedding_jsonb = vector
            existing.model_name = model_name
            existing.updated_at = now_utc
        else:
            session.add(
                CatalogTableEmbedding(
                    table_id=table.id,
                    content_hash=content_hash,
                    document_text=doc_text,
                    embedding_jsonb=vector,
                    model_name=model_name,
                    updated_at=now_utc,
                )
            )
        indexed += 1

    await session.flush()
    return {"indexed": indexed, "skipped": skipped, "total": indexed + skipped}


def _cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> Optional[float]:
    """Computes cosine similarity between two equal-length float vectors."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return None
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _keyword_overlap_score(question: str, document_text: str, ts_rank: float) -> float:
    """Combines normalized PostgreSQL ts_rank with multilingual (Persian/English) token overlap."""
    q_tokens = {tok.lower() for tok in _TOKEN_RE.findall(question) if len(tok) > 1}
    if not q_tokens:
        return min(1.0, max(0.0, float(ts_rank or 0.0)))

    doc_tokens = {tok.lower() for tok in _TOKEN_RE.findall(document_text)}
    overlap = len(q_tokens & doc_tokens) / len(q_tokens)
    ts_norm = min(1.0, max(0.0, float(ts_rank or 0.0)))
    return min(1.0, 0.7 * overlap + 0.3 * ts_norm)


async def _synthesize_rag_answer(
    question: str,
    candidates: List[Dict[str, Any]],
    doc_candidates: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Calls local Ollama /api/chat (format='json') to synthesize a grounded Persian answer
    based strictly on authorized catalog tables and project knowledge document chunks.
    """
    from backend.src.services.ai.ollama_service import OllamaService

    llm_model = settings.OLLAMA_LLM_MODEL

    context_blocks: List[str] = []
    for item in candidates:
        context_blocks.append(
            f"[source_type: TABLE | table_id: {item['table_id']} | database: {item['database_name']} | "
            f"schema: {item['schema_name']} | table: {item['table_name']}]\n"
            f"{item['document_text']}"
        )
    for d in doc_candidates or []:
        page_str = f" | page: {d['page_number']}" if d.get("page_number") else ""
        context_blocks.append(
            f"[source_type: DOCUMENT | document_id: {d['document_id']} | title: {d['document_title']}{page_str}]\n"
            f"{d['content_text']}"
        )

    user_prompt = (
        "شما دستیار هوشمند کاتالوگ داده MetaSphere هستید.\n"
        "فقط و فقط بر اساس متادیتای جداول و اسناد پروژه زیر به پرسش کاربر به زبان فارسی پاسخ دهید.\n"
        "اگر پاسخ در منابع زیر وجود ندارد، صراحتاً اعلام کنید.\n"
        "در فیلد cited_table_ids شناسه جداول و در فیلد cited_document_ids شناسه اسناد استفاده‌شده را قرار دهید.\n\n"
        "منابع مجاز:\n"
        + "\n\n---\n\n".join(context_blocks)
        + f"\n\nپرسش کاربر:\n{question}\n\n"
        'خروجی باید دقیقاً JSON معتبر با ساختار زیر باشد:\n'
        '{"answer": "<پاسخ دقیق به فارسی>", "cited_table_ids": ["<uuid>"], "cited_document_ids": ["<uuid>"]}'
    )

    messages = [
        {
            "role": "system",
            "content": (
                "You are MetaSphere Persian Data Catalog Copilot. "
                "Answer strictly in Persian using ONLY the provided metadata and project documents. "
                "Always return valid JSON with keys 'answer', 'cited_table_ids', and 'cited_document_ids'."
            ),
        },
        {
            "role": "user",
            "content": user_prompt,
        },
    ]

    raw_payload = await OllamaService().generate_chat(messages=messages, response_format="json")

    message_content = ""
    if isinstance(raw_payload, dict):
        msg_obj = raw_payload.get("message")
        if isinstance(msg_obj, dict):
            message_content = str(msg_obj.get("content") or "").strip()

    if not message_content:
        raise OllamaServiceError("پاسخ دریافتی از سرویس Ollama خالی است.", status_code=502)

    try:
        parsed = json.loads(message_content)
    except json.JSONDecodeError:
        # Support plain-text fallback from mocked/non-JSON responses
        parsed = {"answer": message_content, "cited_table_ids": [], "cited_document_ids": []}

    if not isinstance(parsed, dict):
        raise OllamaServiceError("ساختار JSON دریافتی از سرویس Ollama نامعتبر است.", status_code=502)

    answer = str(parsed.get("answer") or "").strip()
    raw_cited_tables = parsed.get("cited_table_ids")
    raw_cited_docs = parsed.get("cited_document_ids")
    cited_table_ids: List[str] = (
        [str(cid).strip() for cid in raw_cited_tables if cid]
        if isinstance(raw_cited_tables, list)
        else []
    )
    cited_doc_ids: List[str] = (
        [str(cid).strip() for cid in raw_cited_docs if cid]
        if isinstance(raw_cited_docs, list)
        else []
    )
    return {
        "answer": answer,
        "cited_table_ids": cited_table_ids,
        "cited_document_ids": cited_doc_ids,
        "model": str(raw_payload.get("model") or llm_model),
    }


async def ask_catalog(
    session: AsyncSession,
    user_ctx: UserContext,
    question: str,
    database_name: Optional[str] = None,
    top_k: int = 6,
) -> Dict[str, Any]:
    """
    RBAC-enforced hybrid RAG Copilot query across BOTH:
    1. Authorized catalog_table_embeddings (via build_table_rbac_filter)
    2. Authorized knowledge_document_chunks (via build_knowledge_doc_rbac_filter)
    Returns typed TABLE and DOCUMENT citations.
    """
    from backend.src.services.ai.knowledge_service import retrieve_authorized_knowledge_chunks

    ts_persian_query = func.plainto_tsquery("simple", func.normalize_persian_text(question))
    ts_english_query = func.plainto_tsquery("english", question)
    ts_rank_expr = (
        func.coalesce(func.ts_rank_cd(CatalogTable.search_vector, ts_persian_query), 0.0)
        + func.coalesce(func.ts_rank_cd(CatalogTable.search_vector, ts_english_query), 0.0)
    ).label("ts_rank")

    stmt = (
        select(
            CatalogTable,
            DatabaseSchema.name.label("schema_name"),
            DatabaseConnection.database_name.label("database_name"),
            CatalogTableEmbedding,
            ts_rank_expr,
        )
        .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
        .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
        .outerjoin(CatalogTableEmbedding, CatalogTableEmbedding.table_id == CatalogTable.id)
        .where(CatalogTable.status != LifecycleStatus.DELETED)
        .options(selectinload(CatalogTable.columns))
    )

    if database_name and database_name.strip():
        stmt = stmt.where(DatabaseConnection.database_name == database_name.strip())

    # CRITICAL SECURITY: Enforce VIEW_METADATA RBAC filter before any document reaches scoring or LLM
    rbac_filter = build_table_rbac_filter(user_ctx=user_ctx, action=PermissionAction.VIEW_METADATA)
    stmt = rbac_filter(stmt)

    res = await session.execute(stmt)
    rows = res.all()

    question_vec: Optional[List[float]] = None
    try:
        question_vec = await embed_text(question)
    except Exception as exc:
        logger.warning("Falling back to keyword/TSVECTOR scoring because embed_text failed: %s", exc)
        question_vec = None

    scored_candidates: List[Dict[str, Any]] = []
    for table, schema_name, db_name, emb, ts_rank in rows:
        doc_text = (
            emb.document_text
            if emb is not None and emb.document_text
            else build_table_document(table, table.columns, db_name, schema_name)
        )
        kw_score = _keyword_overlap_score(question, doc_text, float(ts_rank or 0.0))

        vec_score: Optional[float] = None
        if question_vec is not None and emb is not None and emb.embedding_jsonb:
            vec_score = _cosine_similarity(question_vec, emb.embedding_jsonb)

        relevance = (0.7 * vec_score + 0.3 * kw_score) if vec_score is not None else kw_score
        scored_candidates.append(
            {
                "table_id": table.id,
                "database_name": db_name,
                "schema_name": schema_name,
                "table_name": table.name,
                "document_text": doc_text,
                "relevance_score": round(float(relevance), 4),
            }
        )

    scored_candidates.sort(key=lambda item: item["relevance_score"], reverse=True)
    top_tables = scored_candidates[: max(1, top_k)]

    top_docs = await retrieve_authorized_knowledge_chunks(
        db=session,
        user_ctx=user_ctx,
        query=question,
        query_vec=question_vec,
        top_k=max(1, min(5, top_k)),
    )

    if not top_tables and not top_docs:
        return {
            "answer": "هیچ جدول یا سند مجازی مطابق با سطح دسترسی شما برای پاسخ به این پرسش یافت نشد.",
            "sources": [],
            "model": settings.OLLAMA_LLM_MODEL,
        }

    import inspect

    if top_docs and "doc_candidates" in inspect.signature(_synthesize_rag_answer).parameters:
        synthesis = await _synthesize_rag_answer(
            question=question,
            candidates=top_tables,
            doc_candidates=top_docs,
        )
    else:
        synthesis = await _synthesize_rag_answer(
            question=question,
            candidates=top_tables,
        )

    authorized_tables = {str(item["table_id"]): item for item in top_tables}
    authorized_docs = {str(item["document_id"]): item for item in top_docs}

    cited_sources: List[Dict[str, Any]] = []
    seen_table_ids = set()
    for cid in synthesis.get("cited_table_ids", []):
        if cid in authorized_tables and cid not in seen_table_ids:
            seen_table_ids.add(cid)
            item = authorized_tables[cid]
            cited_sources.append(
                {
                    "source_type": "TABLE",
                    "table_id": item["table_id"],
                    "database_name": item["database_name"],
                    "schema_name": item["schema_name"],
                    "table_name": item["table_name"],
                    "relevance_score": item["relevance_score"],
                }
            )

    seen_doc_ids = set()
    for did in synthesis.get("cited_document_ids", []):
        if did in authorized_docs and did not in seen_doc_ids:
            seen_doc_ids.add(did)
            d = authorized_docs[did]
            cited_sources.append(
                {
                    "source_type": "DOCUMENT",
                    "document_id": d["document_id"],
                    "document_title": d["document_title"],
                    "filename": d["filename"],
                    "page_number": d["page_number"],
                    "relevance_score": d["relevance_score"],
                }
            )

    if not cited_sources:
        for item in top_tables:
            cited_sources.append(
                {
                    "source_type": "TABLE",
                    "table_id": item["table_id"],
                    "database_name": item["database_name"],
                    "schema_name": item["schema_name"],
                    "table_name": item["table_name"],
                    "relevance_score": item["relevance_score"],
                }
            )
        for d in top_docs:
            did_str = str(d["document_id"])
            if did_str not in seen_doc_ids:
                seen_doc_ids.add(did_str)
                cited_sources.append(
                    {
                        "source_type": "DOCUMENT",
                        "document_id": d["document_id"],
                        "document_title": d["document_title"],
                        "filename": d["filename"],
                        "page_number": d["page_number"],
                        "relevance_score": d["relevance_score"],
                    }
                )

    cited_sources.sort(key=lambda s: s["relevance_score"], reverse=True)
    return {
        "answer": synthesis["answer"],
        "sources": cited_sources[: max(1, top_k)],
        "model": synthesis["model"],
    }

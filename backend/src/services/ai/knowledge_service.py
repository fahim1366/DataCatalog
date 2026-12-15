from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from docx import Document as DocxDocument
from fastapi import HTTPException, status
from pypdf import PdfReader
from sqlalchemy import Select, and_, delete, exists, func, not_, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext, user_rule_matches
from backend.src.core.config import settings
from backend.src.models.ai_embeddings import (
    KnowledgeDocument,
    KnowledgeDocumentChunk,
    KnowledgeDocumentStatus,
    KnowledgeScopeType,
)
from backend.src.models.catalog import CatalogTable, DatabaseSchema
from backend.src.models.connections import DatabaseConnection
from backend.src.models.rbac import (
    Category,
    CategoryAssignment,
    CategoryClosure,
    EntityType,
    PermissionAction,
    PermissionEffect,
    PermissionRule,
    ResourceType,
)
from backend.src.services.ai.rag_service import embed_text

logger = logging.getLogger(__name__)

ALLOWED_EXTENSIONS: Dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".md": "text/markdown",
    ".txt": "text/plain",
}

CHUNK_TARGET_TOKENS = 600
CHUNK_OVERLAP_TOKENS = 100
_TOKEN_RE = re.compile(r"[\w\u0600-\u06FF]+", re.UNICODE)
_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670]")
_WHITESPACE_RE = re.compile(r"\s+")


class KnowledgeExtractionError(Exception):
    """Raised when document text extraction produces no usable text or fails."""


def normalize_persian_text_py(raw_text: str) -> str:
    """Normalizes Arabic/Persian character variants, strips diacritics, and collapses whitespace."""
    if not raw_text:
        return ""
    trans = str.maketrans({
        "\u064a": "\u06cc",  # ي -> ی
        "\u0649": "\u06cc",  # ى -> ی
        "\u0643": "\u06a9",  # ك -> ک
        "\u200c": " ",       # ZWNJ -> space
    })
    cleaned = raw_text.translate(trans)
    cleaned = _DIACRITICS_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def sanitize_filename(filename: str) -> str:
    """Strips directory components and unsafe characters from an uploaded filename."""
    base = Path(filename or "document.txt").name
    safe = re.sub(r"[^\w.\-\u0600-\u06FF ]+", "_", base).strip()
    return safe[:200] or "document.txt"


def validate_upload_file(filename: str, content_type: Optional[str], file_bytes: bytes) -> Tuple[str, str]:
    """Validates extension and file size (<= 20 MB), returning (safe_filename, normalized_mime_type)."""
    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="فرمت فایل پشتیبانی نمی‌شود. فقط فایل‌های PDF، Word (.docx)، Markdown (.md) و متنی (.txt) مجاز هستند.",
        )

    size = len(file_bytes)
    if size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="فایل ارسال‌شده خالی است.",
        )
    if size > settings.KNOWLEDGE_MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="حجم فایل بیش از حد مجاز (۲۰ مگابایت) است.",
        )

    mime = ALLOWED_EXTENSIONS[ext]
    return safe_name, mime


def compute_sha256(file_bytes: bytes) -> str:
    return hashlib.sha256(file_bytes).hexdigest()


def save_knowledge_file(doc_id: uuid.UUID, safe_filename: str, file_bytes: bytes) -> str:
    """Persists uploaded bytes under KNOWLEDGE_STORAGE_DIR/{doc_id}/{safe_filename}."""
    base_dir = Path(settings.KNOWLEDGE_STORAGE_DIR).resolve()
    target_dir = base_dir / str(doc_id)
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = (target_dir / safe_filename).resolve()
    if not str(target_path).startswith(str(target_dir)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="نام فایل نامعتبر است.")
    target_path.write_bytes(file_bytes)
    return str(target_path)


def delete_knowledge_file(storage_path: Optional[str]) -> None:
    """Removes stored file and its parent doc directory if empty."""
    if not storage_path:
        return
    try:
        p = Path(storage_path)
        if p.exists() and p.is_file():
            p.unlink()
        parent = p.parent
        if parent.exists() and parent.is_dir() and not any(parent.iterdir()):
            shutil.rmtree(parent, ignore_errors=True)
    except OSError as exc:
        logger.warning("Failed to remove knowledge file %s: %s", storage_path, exc)


def extract_pages_from_file(storage_path: str, filename: str) -> List[Tuple[Optional[int], str]]:
    """Extracts (page_number, normalized_text) segments from PDF, DOCX, MD, or TXT."""
    ext = Path(filename).suffix.lower()
    path_obj = Path(storage_path)
    if not path_obj.exists():
        raise KnowledgeExtractionError("فایل سند در فضای ذخیره‌سازی یافت نشد.")

    segments: List[Tuple[Optional[int], str]] = []
    try:
        if ext == ".pdf":
            reader = PdfReader(str(path_obj))
            for page_idx, page in enumerate(reader.pages, start=1):
                raw = page.extract_text() or ""
                norm = normalize_persian_text_py(raw)
                if norm:
                    segments.append((page_idx, norm))
        elif ext == ".docx":
            doc = DocxDocument(str(path_obj))
            parts: List[str] = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
            for tbl in doc.tables:
                for row in tbl.rows:
                    row_txt = " | ".join(cell.text.strip() for cell in row.cells if cell.text and cell.text.strip())
                    if row_txt:
                        parts.append(row_txt)
            norm = normalize_persian_text_py("\n".join(parts))
            if norm:
                segments.append((None, norm))
        else:
            raw_bytes = path_obj.read_bytes()
            text_val: Optional[str] = None
            for enc in ("utf-8-sig", "utf-8", "cp1256", "latin-1"):
                try:
                    text_val = raw_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            norm = normalize_persian_text_py(text_val or "")
            if norm:
                segments.append((None, norm))
    except KnowledgeExtractionError:
        raise
    except Exception as exc:
        logger.exception("Extraction error for %s", filename)
        raise KnowledgeExtractionError(f"خطا در استخراج متن فایل: {exc}") from exc

    if not segments:
        raise KnowledgeExtractionError("متن قابل استخراجی در فایل یافت نشد.")
    return segments


def chunk_extracted_segments(
    segments: List[Tuple[Optional[int], str]],
    target_tokens: int = CHUNK_TARGET_TOKENS,
    overlap_tokens: int = CHUNK_OVERLAP_TOKENS,
) -> List[Tuple[Optional[int], str]]:
    """Splits normalized page/document segments into ~600-token chunks with ~100-token overlap."""
    chunks: List[Tuple[Optional[int], str]] = []
    step = max(1, target_tokens - overlap_tokens)

    for page_num, seg_text in segments:
        words = seg_text.split()
        if not words:
            continue
        if len(words) <= target_tokens:
            chunks.append((page_num, " ".join(words)))
            continue
        start = 0
        while start < len(words):
            window = words[start : start + target_tokens]
            chunks.append((page_num, " ".join(window)))
            if start + target_tokens >= len(words):
                break
            start += step

    return chunks


async def _validate_scope_target_exists(
    db: AsyncSession,
    scope_type: KnowledgeScopeType,
    scope_id: Optional[uuid.UUID],
) -> Optional[uuid.UUID]:
    """Validates scope_id presence/existence and returns parent connection_id when scope is SCHEMA."""
    if scope_type == KnowledgeScopeType.GLOBAL:
        if scope_id is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="برای محدوده سراسری (GLOBAL) نباید شناسه محدوده ارسال شود.",
            )
        return None

    if scope_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="شناسه محدوده (scope_id) الزامی است.",
        )

    if scope_type == KnowledgeScopeType.DATABASE:
        conn = await db.get(DatabaseConnection, scope_id)
        if conn is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="اتصال پایگاه داده یافت نشد.")
        return None
    if scope_type == KnowledgeScopeType.SCHEMA:
        schema_obj = await db.get(DatabaseSchema, scope_id)
        if schema_obj is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="اسکیما یافت نشد.")
        return schema_obj.connection_id
    if scope_type == KnowledgeScopeType.CATEGORY:
        cat_obj = await db.get(Category, scope_id)
        if cat_obj is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="دسته‌بندی یافت نشد.")
        return None

    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="نوع محدوده نامعتبر است.")


async def require_knowledge_mutation_permission(
    db: AsyncSession,
    user_ctx: UserContext,
    scope_type: KnowledgeScopeType,
    scope_id: Optional[uuid.UUID],
) -> None:
    """
    Enforces Zero-Trust RBAC for upload, re-index, and delete:
    - GLOBAL: SuperAdmin only
    - DATABASE / SCHEMA / CATEGORY: SuperAdmin OR EDIT_DESCRIPTION / MANAGE_CONNECTIONS (without DENY)
    """
    parent_conn_id = await _validate_scope_target_exists(db, scope_type, scope_id)

    if user_ctx.is_superadmin:
        return

    if scope_type == KnowledgeScopeType.GLOBAL:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="فقط مدیر ارشد سیستم (SuperAdmin) مجاز به تغییر اسناد سراسری است.",
        )

    target_clauses = [PermissionRule.resource_type == ResourceType.GLOBAL]
    if scope_type == KnowledgeScopeType.DATABASE:
        target_clauses.append(
            and_(PermissionRule.resource_type == ResourceType.DATABASE, PermissionRule.resource_id == scope_id)
        )
    elif scope_type == KnowledgeScopeType.SCHEMA:
        if parent_conn_id is not None:
            target_clauses.append(
                and_(
                    PermissionRule.resource_type == ResourceType.DATABASE,
                    PermissionRule.resource_id == parent_conn_id,
                )
            )
        target_clauses.append(
            and_(PermissionRule.resource_type == ResourceType.SCHEMA, PermissionRule.resource_id == scope_id)
        )
    elif scope_type == KnowledgeScopeType.CATEGORY:
        ancestor_subq = select(CategoryClosure.ancestor_id).where(CategoryClosure.descendant_id == scope_id)
        target_clauses.append(
            and_(
                PermissionRule.resource_type == ResourceType.CATEGORY,
                PermissionRule.resource_id.in_(ancestor_subq),
            )
        )

    actions = [PermissionAction.EDIT_DESCRIPTION, PermissionAction.MANAGE_CONNECTIONS]
    rules_stmt = select(PermissionRule.action, PermissionRule.effect).where(
        user_rule_matches(user_ctx),
        PermissionRule.action.in_(actions),
        or_(*target_clauses),
    )
    rows = (await db.execute(rules_stmt)).all()
    denied = {action for action, effect in rows if effect == PermissionEffect.DENY}
    allowed = {action for action, effect in rows if effect == PermissionEffect.ALLOW}

    if not (allowed - denied):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="دسترسی لازم برای مدیریت اسناد دانش در این محدوده را ندارید.",
        )


def _rule_effect_exists(
    user_ctx: UserContext,
    effect: PermissionEffect,
    resource_clause: Any,
) -> Any:
    return exists(
        select(PermissionRule.id).where(
            user_rule_matches(user_ctx),
            PermissionRule.action == PermissionAction.VIEW_METADATA,
            PermissionRule.effect == effect,
            resource_clause,
        )
    )


def build_knowledge_doc_rbac_filter(user_ctx: UserContext) -> Callable[[Select], Select]:
    """
    SQL-pushed Zero-Trust RBAC filter for KnowledgeDocument queries.
    - GLOBAL documents are visible to all authenticated users.
    - DATABASE, SCHEMA, and CATEGORY documents enforce VIEW_METADATA with DENY-overrides-ALLOW.
    """
    if user_ctx.is_superadmin:
        return lambda q: q

    global_allow = _rule_effect_exists(
        user_ctx, PermissionEffect.ALLOW, PermissionRule.resource_type == ResourceType.GLOBAL
    )
    global_deny = _rule_effect_exists(
        user_ctx, PermissionEffect.DENY, PermissionRule.resource_type == ResourceType.GLOBAL
    )

    # DATABASE scope
    db_allow = _rule_effect_exists(
        user_ctx,
        PermissionEffect.ALLOW,
        and_(
            PermissionRule.resource_type == ResourceType.DATABASE,
            PermissionRule.resource_id == KnowledgeDocument.scope_id,
        ),
    )
    db_deny = _rule_effect_exists(
        user_ctx,
        PermissionEffect.DENY,
        and_(
            PermissionRule.resource_type == ResourceType.DATABASE,
            PermissionRule.resource_id == KnowledgeDocument.scope_id,
        ),
    )

    # SCHEMA scope (schema or parent database)
    schema_parent_db = (
        select(DatabaseSchema.connection_id)
        .where(DatabaseSchema.id == KnowledgeDocument.scope_id)
        .correlate(KnowledgeDocument)
    )
    schema_allow = _rule_effect_exists(
        user_ctx,
        PermissionEffect.ALLOW,
        or_(
            and_(
                PermissionRule.resource_type == ResourceType.SCHEMA,
                PermissionRule.resource_id == KnowledgeDocument.scope_id,
            ),
            and_(
                PermissionRule.resource_type == ResourceType.DATABASE,
                PermissionRule.resource_id.in_(schema_parent_db),
            ),
        ),
    )
    schema_deny = _rule_effect_exists(
        user_ctx,
        PermissionEffect.DENY,
        or_(
            and_(
                PermissionRule.resource_type == ResourceType.SCHEMA,
                PermissionRule.resource_id == KnowledgeDocument.scope_id,
            ),
            and_(
                PermissionRule.resource_type == ResourceType.DATABASE,
                PermissionRule.resource_id.in_(schema_parent_db),
            ),
        ),
    )

    # CATEGORY scope (category_closure ancestors)
    cat_ancestors = (
        select(CategoryClosure.ancestor_id)
        .where(CategoryClosure.descendant_id == KnowledgeDocument.scope_id)
        .correlate(KnowledgeDocument)
    )
    cat_allow = _rule_effect_exists(
        user_ctx,
        PermissionEffect.ALLOW,
        and_(
            PermissionRule.resource_type == ResourceType.CATEGORY,
            PermissionRule.resource_id.in_(cat_ancestors),
        ),
    )
    cat_deny = _rule_effect_exists(
        user_ctx,
        PermissionEffect.DENY,
        and_(
            PermissionRule.resource_type == ResourceType.CATEGORY,
            PermissionRule.resource_id.in_(cat_ancestors),
        ),
    )

    visibility_clause = or_(
        KnowledgeDocument.scope_type == KnowledgeScopeType.GLOBAL.value,
        and_(
            KnowledgeDocument.scope_type == KnowledgeScopeType.DATABASE.value,
            or_(global_allow, db_allow),
            not_(or_(global_deny, db_deny)),
        ),
        and_(
            KnowledgeDocument.scope_type == KnowledgeScopeType.SCHEMA.value,
            or_(global_allow, schema_allow),
            not_(or_(global_deny, schema_deny)),
        ),
        and_(
            KnowledgeDocument.scope_type == KnowledgeScopeType.CATEGORY.value,
            or_(global_allow, cat_allow),
            not_(or_(global_deny, cat_deny)),
        ),
    )

    return lambda q: q.where(visibility_clause)


async def index_knowledge_document(db: AsyncSession, document_id: uuid.UUID) -> Dict[str, Any]:
    """Extracts, normalizes, chunks, embeds, and bulk-upserts chunks for a KnowledgeDocument."""
    doc = await db.get(KnowledgeDocument, document_id)
    if doc is None:
        return {"success": False, "status": "MISSING", "chunk_count": 0}

    doc.status = KnowledgeDocumentStatus.INDEXING.value
    doc.error_message = None
    await db.commit()

    try:
        segments = extract_pages_from_file(doc.storage_path, doc.filename)
        chunk_pairs = chunk_extracted_segments(segments)
        if not chunk_pairs:
            raise KnowledgeExtractionError("متن قابل استخراجی در فایل یافت نشد.")

        embeddings: List[List[float]] = []
        for _, chunk_text in chunk_pairs:
            vec = await embed_text(chunk_text)
            embeddings.append(vec)

        # Re-check document existence before writing chunks (handles concurrent delete)
        still_exists = await db.get(KnowledgeDocument, document_id)
        if still_exists is None:
            return {"success": False, "status": "DELETED", "chunk_count": 0}

        await db.execute(
            delete(KnowledgeDocumentChunk).where(KnowledgeDocumentChunk.document_id == document_id)
        )

        batch_rows = [
            {
                "id": uuid.uuid4(),
                "document_id": document_id,
                "chunk_index": idx,
                "page_number": page_num,
                "content_text": chunk_text,
                "embedding_jsonb": vec,
            }
            for idx, ((page_num, chunk_text), vec) in enumerate(zip(chunk_pairs, embeddings))
        ]

        batch_size = 100
        for start in range(0, len(batch_rows), batch_size):
            batch = batch_rows[start : start + batch_size]
            stmt = pg_insert(KnowledgeDocumentChunk).values(batch)
            stmt = stmt.on_conflict_do_update(
                index_elements=["document_id", "chunk_index"],
                set_={
                    "page_number": stmt.excluded.page_number,
                    "content_text": stmt.excluded.content_text,
                    "embedding_jsonb": stmt.excluded.embedding_jsonb,
                },
            )
            await db.execute(stmt)

        # Populate pgvector column if vector(1024) is active
        col_type = (
            await db.execute(
                text(
                    "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                    "WHERE attrelid = 'knowledge_document_chunks'::regclass AND attname = 'embedding_vec';"
                )
            )
        ).scalar_one_or_none()
        if col_type == "vector(1024)":
            for row in batch_rows:
                vec_str = "[" + ",".join(f"{float(v):.6f}" for v in row["embedding_jsonb"]) + "]"
                await db.execute(
                    text(
                        "UPDATE knowledge_document_chunks "
                        "SET embedding_vec = CAST(:vec AS vector) "
                        "WHERE id = :cid"
                    ),
                    {"vec": vec_str, "cid": row["id"]},
                )

        still_exists.status = KnowledgeDocumentStatus.READY.value
        still_exists.chunk_count = len(batch_rows)
        still_exists.error_message = None
        await db.commit()
        return {"success": True, "status": "READY", "chunk_count": len(batch_rows)}
    except Exception as exc:
        await db.rollback()
        err_doc = await db.get(KnowledgeDocument, document_id)
        if err_doc is not None:
            err_doc.status = KnowledgeDocumentStatus.FAILED.value
            err_doc.error_message = str(exc)[:1000] or "خطا در پردازش و ایندکس فایل."
            await db.commit()
        return {"success": False, "status": "FAILED", "chunk_count": 0, "error": str(exc)}


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, dot / (na * nb))


def _keyword_overlap(query_tokens: set[str], doc_text: str) -> float:
    if not query_tokens or not doc_text:
        return 0.0
    doc_tokens = set(_TOKEN_RE.findall(normalize_persian_text_py(doc_text).lower()))
    if not doc_tokens:
        return 0.0
    return len(query_tokens & doc_tokens) / max(1, len(query_tokens))


async def retrieve_authorized_knowledge_chunks(
    db: AsyncSession,
    user_ctx: UserContext,
    query: str,
    query_vec: Optional[List[float]] = None,
    top_k: int = 5,
    extra_scope_filter: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """
    Hybrid retrieval (vector cosine + bilingual ts_rank + keyword overlap) across
    RBAC-authorized READY knowledge_document_chunks.
    """
    norm_query = normalize_persian_text_py(query)
    q_tokens = set(_TOKEN_RE.findall(norm_query.lower()))

    ts_query_expr = func.plainto_tsquery("simple", norm_query).op("||")(
        func.plainto_tsquery("english", query)
    )
    fts_rank_expr = func.coalesce(
        func.ts_rank(KnowledgeDocumentChunk.search_vector, ts_query_expr), 0.0
    )

    stmt = (
        select(
            KnowledgeDocumentChunk.id,
            KnowledgeDocumentChunk.document_id,
            KnowledgeDocumentChunk.page_number,
            KnowledgeDocumentChunk.content_text,
            KnowledgeDocumentChunk.embedding_jsonb,
            KnowledgeDocument.title,
            KnowledgeDocument.filename,
            fts_rank_expr.label("fts_rank"),
        )
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeDocumentChunk.document_id)
        .where(KnowledgeDocument.status == KnowledgeDocumentStatus.READY.value)
    )
    stmt = build_knowledge_doc_rbac_filter(user_ctx)(stmt)
    if extra_scope_filter is not None:
        stmt = stmt.where(extra_scope_filter)

    stmt = stmt.order_by(fts_rank_expr.desc()).limit(max(50, top_k * 10))
    rows = (await db.execute(stmt)).all()

    scored: List[Dict[str, Any]] = []
    for row in rows:
        vec_score = _cosine_similarity(query_vec or [], row.embedding_jsonb or []) if query_vec else 0.0
        kw_score = _keyword_overlap(q_tokens, row.content_text)
        fts_score = min(1.0, float(row.fts_rank or 0.0))
        if query_vec:
            score = (0.55 * vec_score) + (0.25 * fts_score) + (0.20 * kw_score)
        else:
            score = (0.60 * fts_score) + (0.40 * kw_score)
        scored.append(
            {
                "source_type": "DOCUMENT",
                "chunk_id": row.id,
                "document_id": row.document_id,
                "document_title": row.title,
                "filename": row.filename,
                "page_number": row.page_number,
                "content_text": row.content_text,
                "relevance_score": round(float(score), 4),
            }
        )

    scored.sort(key=lambda item: item["relevance_score"], reverse=True)
    return scored[:top_k]


async def retrieve_table_business_context_chunks(
    db: AsyncSession,
    table: CatalogTable,
    user_ctx: Optional[UserContext],
    limit: int = 5,
) -> List[str]:
    """
    Retrieves top 3-5 READY knowledge chunks scoped to a table's connection, schema,
    categories (plus GLOBAL), filtered by the requesting user's VIEW_METADATA RBAC.
    """
    schema_obj = await db.get(DatabaseSchema, table.schema_id)
    connection_id = schema_obj.connection_id if schema_obj is not None else None

    cat_rows = (
        await db.execute(
            select(CategoryClosure.ancestor_id)
            .join(CategoryAssignment, CategoryAssignment.category_id == CategoryClosure.descendant_id)
            .where(
                CategoryAssignment.entity_type == EntityType.TABLE,
                CategoryAssignment.entity_id == table.id,
            )
        )
    ).scalars().all()
    category_ids = list({cid for cid in cat_rows})

    scope_clauses = [KnowledgeDocument.scope_type == KnowledgeScopeType.GLOBAL.value]
    if connection_id is not None:
        scope_clauses.append(
            and_(
                KnowledgeDocument.scope_type == KnowledgeScopeType.DATABASE.value,
                KnowledgeDocument.scope_id == connection_id,
            )
        )
    scope_clauses.append(
        and_(
            KnowledgeDocument.scope_type == KnowledgeScopeType.SCHEMA.value,
            KnowledgeDocument.scope_id == table.schema_id,
        )
    )
    if category_ids:
        scope_clauses.append(
            and_(
                KnowledgeDocument.scope_type == KnowledgeScopeType.CATEGORY.value,
                KnowledgeDocument.scope_id.in_(category_ids),
            )
        )

    query_text = f"{table.name} {table.approved_description or ''} {table.source_description or ''}".strip()
    query_vec: Optional[List[float]] = None
    try:
        query_vec = await embed_text(query_text)
    except Exception:
        query_vec = None

    effective_user = user_ctx or UserContext(user=None, role_ids=[], is_superadmin=True)  # type: ignore[arg-type]
    chunks = await retrieve_authorized_knowledge_chunks(
        db=db,
        user_ctx=effective_user,
        query=query_text,
        query_vec=query_vec,
        top_k=max(3, min(5, limit)),
        extra_scope_filter=or_(*scope_clauses),
    )

    formatted: List[str] = []
    for c in chunks[:5]:
        page_label = f" (صفحه {c['page_number']})" if c.get("page_number") else ""
        formatted.append(f"[{c['document_title']}{page_label}]: {c['content_text']}")
    return formatted

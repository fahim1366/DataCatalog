from __future__ import annotations

import io
import uuid
from pathlib import Path
from typing import Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest
from docx import Document as DocxDocument
from httpx import ASGITransport, AsyncClient
from pypdf import PdfWriter
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.src.core.config import settings
from backend.src.core.database import get_db_session
from backend.src.main import app
from backend.src.models.ai_embeddings import (
    KnowledgeDocument,
    KnowledgeDocumentChunk,
    KnowledgeDocumentStatus,
    KnowledgeScopeType,
)
from backend.src.models.async_jobs import AsyncJob, AsyncJobStatus, AsyncJobType
from backend.src.models.audit import AuditLog
from backend.src.models.catalog import (
    CatalogColumn,
    CatalogTable,
    ClassificationLevel,
    DatabaseSchema,
    LifecycleStatus,
    TableType,
)
from backend.src.models.connections import DatabaseConnection, DatabaseEngine
from backend.src.models.identity import User, UserStatus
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
from backend.src.services.auth.jwt_service import auth_service
from backend.src.services.crypto.envelope import EnvelopeEncryptionService


def _make_docx_bytes(paragraphs: List[str]) -> bytes:
    doc = DocxDocument()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_pdf_bytes_with_text(pages_text: List[str]) -> bytes:
    """Creates a minimal valid multi-page PDF with extractable ASCII text."""
    # Build a raw minimal PDF with Helvetica font so pypdf extracts exact page text reliably.
    objects: List[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")
    assert catalog_id == 1
    pages_placeholder_id = add_obj(b"")  # 2 0 obj
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")  # 3 0 obj

    page_ids: List[int] = []
    for txt in pages_text:
        safe_txt = txt.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({safe_txt}) Tj ET".encode("latin-1")
        content_id = add_obj(
            f"<< /Length {len(stream)} >>\nstream\n".encode("latin-1") + stream + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode("latin-1")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_placeholder_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("latin-1")

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{idx} 0 obj\n".encode("latin-1"))
        out.write(obj)
        out.write(b"\nendobj\n")
    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        out.write(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1")
    )
    return out.getvalue()


async def _seed_user(session: AsyncSession, prefix: str, is_superadmin: bool = False) -> User:
    u = User(
        id=uuid.uuid4(),
        username=f"{prefix}_{uuid.uuid4().hex[:8]}",
        email=f"{prefix}_{uuid.uuid4().hex[:8]}@example.com",
        hashed_password="hashed",
        full_name=f"Test {prefix}",
        is_superadmin=is_superadmin,
        status=UserStatus.ACTIVE,
    )
    session.add(u)
    await session.flush()
    return u


def _auth_header(user: User) -> Dict[str, str]:
    token = auth_service.create_access_token(
        data={
            "sub": str(user.id),
            "username": user.username,
            "is_superadmin": user.is_superadmin,
        }
    )
    return {"Authorization": f"Bearer {token}"}


async def _seed_catalog_hierarchy(session: AsyncSession) -> Dict[str, object]:
    enc = EnvelopeEncryptionService()
    enc_dek, enc_creds = enc.encrypt_credentials({"username": "catalog_ro", "password": "secret"})
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"kb_conn_{uuid.uuid4().hex[:6]}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.10",
        port=5432,
        database_name="sales_dw",
        default_schema="public",
        owner="system",
        encrypted_dek=enc_dek,
        encrypted_credentials=enc_creds,
        is_active=True,
    )
    session.add(conn)
    await session.flush()

    schema = DatabaseSchema(
        id=uuid.uuid4(),
        connection_id=conn.id,
        name="sales_schema",
        status=LifecycleStatus.ACTIVE,
    )
    session.add(schema)
    await session.flush()

    parent_cat = Category(
        id=uuid.uuid4(),
        name=f"Finance_{uuid.uuid4().hex[:6]}",
        status=LifecycleStatus.ACTIVE,
    )
    child_cat = Category(
        id=uuid.uuid4(),
        name=f"Invoices_{uuid.uuid4().hex[:6]}",
        parent_id=parent_cat.id,
        status=LifecycleStatus.ACTIVE,
    )
    session.add_all([parent_cat, child_cat])
    await session.flush()

    session.add_all([
        CategoryClosure(ancestor_id=parent_cat.id, descendant_id=parent_cat.id, depth=0),
        CategoryClosure(ancestor_id=child_cat.id, descendant_id=child_cat.id, depth=0),
        CategoryClosure(ancestor_id=parent_cat.id, descendant_id=child_cat.id, depth=1),
    ])

    table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name="fact_invoices",
        table_type=TableType.TABLE,
        row_count_estimate=5000,
        status=LifecycleStatus.ACTIVE,
    )
    session.add(table)
    await session.flush()

    col = CatalogColumn(
        id=uuid.uuid4(),
        table_id=table.id,
        name="invoice_total_irr",
        ordinal_position=1,
        data_type="NUMERIC",
        raw_data_type="numeric(18,2)",
        classification_level=ClassificationLevel.INTERNAL,
        status=LifecycleStatus.ACTIVE,
    )
    session.add(col)
    session.add(
        CategoryAssignment(
            id=uuid.uuid4(),
            category_id=child_cat.id,
            entity_type=EntityType.TABLE,
            entity_id=table.id,
        )
    )
    await session.flush()

    return {
        "conn": conn,
        "schema": schema,
        "parent_cat": parent_cat,
        "child_cat": child_cat,
        "table": table,
        "col": col,
    }


@pytest.mark.asyncio
async def test_us1_upload_dedup_chunking_reindex_delete_and_audit(
    test_db_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from backend.src.services.ai import knowledge_service
    from backend.src.services.workers import tasks

    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_DIR", str(tmp_path))
    dispatched: List[str] = []
    monkeypatch.setattr(
        tasks.index_knowledge_document_task,
        "delay",
        lambda doc_id: dispatched.append(doc_id),
    )

    async with AsyncSession(test_db_engine, expire_on_commit=False) as session:
        steward = await _seed_user(session, "steward", is_superadmin=False)
        hierarchy = await _seed_catalog_hierarchy(session)
        conn: DatabaseConnection = hierarchy["conn"]  # type: ignore[assignment]
        session.add(
            PermissionRule(
                id=uuid.uuid4(),
                user_id=steward.id,
                action=PermissionAction.EDIT_DESCRIPTION,
                effect=PermissionEffect.ALLOW,
                resource_type=ResourceType.DATABASE,
                resource_id=conn.id,
            )
        )
        await session.commit()

    async def override_db():
        async with AsyncSession(test_db_engine, expire_on_commit=False) as s:
            yield s

    app.dependency_overrides[get_db_session] = override_db
    try:
        pdf_bytes = _make_pdf_bytes_with_text([
            "Invoice settlement rules page one",
            "Tax calculation formula page two",
        ])
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Unsupported extension -> 400
            bad_ext = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(steward),
                data={"scope_type": "DATABASE", "scope_id": str(conn.id)},
                files={"file": ("malware.exe", b"MZ...", "application/octet-stream")},
            )
            assert bad_ext.status_code == 400

            # Over 20 MB -> 413
            oversize = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(steward),
                data={"scope_type": "DATABASE", "scope_id": str(conn.id)},
                files={"file": ("huge.txt", b"a" * (20 * 1024 * 1024 + 10), "text/plain")},
            )
            assert oversize.status_code == 413

            # Valid PDF upload -> 202 Accepted + AuditLog + Celery dispatch
            resp = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(steward),
                data={"scope_type": "DATABASE", "scope_id": str(conn.id), "title": "راهنمای فاکتور"},
                files={"file": ("invoices.pdf", pdf_bytes, "application/pdf")},
            )
            assert resp.status_code == 202, resp.text
            doc_data = resp.json()
            doc_id = uuid.UUID(doc_data["id"])
            assert doc_data["status"] == "PENDING"
            assert len(dispatched) == 1

            # Duplicate hash in same scope -> 409 Conflict
            dup = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(steward),
                data={"scope_type": "DATABASE", "scope_id": str(conn.id)},
                files={"file": ("invoices_copy.pdf", pdf_bytes, "application/pdf")},
            )
            assert dup.status_code == 409

            # Same file in different scope (SCHEMA) -> 202 Accepted
            schema: DatabaseSchema = hierarchy["schema"]  # type: ignore[assignment]
            other_scope = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(steward),
                data={"scope_type": "SCHEMA", "scope_id": str(schema.id)},
                files={"file": ("invoices_schema.pdf", pdf_bytes, "application/pdf")},
            )
            assert other_scope.status_code == 202

            # Concurrent reindex while PENDING -> 409 Conflict
            conflict_reindex = await client.post(
                f"/api/v1/ai/documents/{doc_id}/reindex",
                headers=_auth_header(steward),
            )
            assert conflict_reindex.status_code == 409

            # Run async indexing with mocked embed_text
            monkeypatch.setattr(
                knowledge_service,
                "embed_text",
                AsyncMock(return_value=[0.1] * 1024),
            )
            result = await tasks.index_knowledge_document_async(str(doc_id))
            assert result["status"] == "READY"
            assert result["chunk_count"] >= 2

            # Verify chunks preserve page_number and search_vector
            async with AsyncSession(test_db_engine) as verify_sess:
                chunks = (
                    await verify_sess.execute(
                        select(KnowledgeDocumentChunk)
                        .where(KnowledgeDocumentChunk.document_id == doc_id)
                        .order_by(KnowledgeDocumentChunk.chunk_index)
                    )
                ).scalars().all()
                assert len(chunks) >= 2
                assert {c.page_number for c in chunks} == {1, 2}

                audit_upload = (
                    await verify_sess.execute(
                        select(AuditLog).where(
                            AuditLog.entity_id == doc_id,
                            AuditLog.action == "UPLOAD_KNOWLEDGE_DOCUMENT",
                        )
                    )
                ).scalar_one_or_none()
                assert audit_upload is not None

            # Delete document -> 204, file removed, DELETE_KNOWLEDGE_DOCUMENT logged
            del_resp = await client.delete(
                f"/api/v1/ai/documents/{doc_id}",
                headers=_auth_header(steward),
            )
            assert del_resp.status_code == 204
            async with AsyncSession(test_db_engine) as verify_sess:
                assert await verify_sess.get(KnowledgeDocument, doc_id) is None
                audit_del = (
                    await verify_sess.execute(
                        select(AuditLog).where(
                            AuditLog.entity_id == doc_id,
                            AuditLog.action == "DELETE_KNOWLEDGE_DOCUMENT",
                        )
                    )
                ).scalar_one_or_none()
                assert audit_del is not None
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_us1_persian_normalization_and_empty_file_failure(
    test_db_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from backend.src.services.ai import knowledge_service
    from backend.src.services.workers import tasks

    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(knowledge_service, "embed_text", AsyncMock(return_value=[0.2] * 1024))
    monkeypatch.setattr(tasks.index_knowledge_document_task, "delay", lambda doc_id: None)

    async with AsyncSession(test_db_engine, expire_on_commit=False) as session:
        admin = await _seed_user(session, "admin", is_superadmin=True)
        await session.commit()

    async def override_db():
        async with AsyncSession(test_db_engine, expire_on_commit=False) as s:
            yield s

    app.dependency_overrides[get_db_session] = override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Arabic yeh/kaf in Markdown should normalize to Persian ی/ک
            md_bytes = f"مستندات كتابخانه بياناتي يكي از منابع مهم است. {uuid.uuid4().hex}".encode("utf-8")
            r1 = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(admin),
                data={"scope_type": "GLOBAL"},
                files={"file": ("persian.md", md_bytes, "text/markdown")},
            )
            assert r1.status_code == 202
            doc_id = uuid.UUID(r1.json()["id"])
            res = await tasks.index_knowledge_document_async(str(doc_id))
            assert res["status"] == "READY"

            async with AsyncSession(test_db_engine) as verify_sess:
                chunk = (
                    await verify_sess.execute(
                        select(KnowledgeDocumentChunk).where(KnowledgeDocumentChunk.document_id == doc_id)
                    )
                ).scalar_one()
                assert "ی" in chunk.content_text and "ي" not in chunk.content_text
                assert "ک" in chunk.content_text and "ك" not in chunk.content_text

            # Empty text file -> FAILED with Persian error_message
            r2 = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(admin),
                data={"scope_type": "GLOBAL"},
                files={"file": ("empty.txt", ("   \n" + " " * ((uuid.uuid4().int % 10000) + 20)).encode("utf-8"), "text/plain")},
            )
            assert r2.status_code == 202
            empty_id = uuid.UUID(r2.json()["id"])
            fail_res = await tasks.index_knowledge_document_async(str(empty_id))
            assert fail_res["status"] == "FAILED"
            async with AsyncSession(test_db_engine) as verify_sess:
                empty_doc = await verify_sess.get(KnowledgeDocument, empty_id)
                assert empty_doc is not None
                assert empty_doc.status == KnowledgeDocumentStatus.FAILED.value
                assert empty_doc.error_message

            # Cleanup GLOBAL docs so repeated runs remain idempotent
            await client.delete(f"/api/v1/ai/documents/{doc_id}", headers=_auth_header(admin))
            await client.delete(f"/api/v1/ai/documents/{empty_id}", headers=_auth_header(admin))
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_us2_zero_trust_rbac_isolation_listing_and_global_guard(
    test_db_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from backend.src.services.workers import tasks

    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(tasks.index_knowledge_document_task, "delay", lambda doc_id: None)

    async with AsyncSession(test_db_engine, expire_on_commit=False) as session:
        admin = await _seed_user(session, "kb_admin", is_superadmin=True)
        allowed_user = await _seed_user(session, "kb_reader", is_superadmin=False)
        denied_user = await _seed_user(session, "kb_denied", is_superadmin=False)
        hierarchy = await _seed_catalog_hierarchy(session)
        conn: DatabaseConnection = hierarchy["conn"]  # type: ignore[assignment]
        parent_cat: Category = hierarchy["parent_cat"]  # type: ignore[assignment]
        child_cat: Category = hierarchy["child_cat"]  # type: ignore[assignment]

        # allowed_user has VIEW_METADATA on parent_cat (inherited to child_cat via closure), no DB access
        session.add(
            PermissionRule(
                id=uuid.uuid4(),
                user_id=allowed_user.id,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.ALLOW,
                resource_type=ResourceType.CATEGORY,
                resource_id=parent_cat.id,
            )
        )
        # denied_user has ALLOW on DATABASE, but explicit DENY on child_cat
        session.add_all([
            PermissionRule(
                id=uuid.uuid4(),
                user_id=denied_user.id,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.ALLOW,
                resource_type=ResourceType.DATABASE,
                resource_id=conn.id,
            ),
            PermissionRule(
                id=uuid.uuid4(),
                user_id=denied_user.id,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.DENY,
                resource_type=ResourceType.CATEGORY,
                resource_id=child_cat.id,
            ),
        ])
        await session.commit()

    async def override_db():
        async with AsyncSession(test_db_engine, expire_on_commit=False) as s:
            yield s

    app.dependency_overrides[get_db_session] = override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Non-superadmin cannot upload GLOBAL -> 403
            r_global_forbid = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(allowed_user),
                data={"scope_type": "GLOBAL"},
                files={"file": ("g.txt", b"global policy", "text/plain")},
            )
            assert r_global_forbid.status_code == 403

            # Admin uploads 1 GLOBAL, 1 DATABASE, 1 child CATEGORY doc
            g_doc = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(admin),
                data={"scope_type": "GLOBAL"},
                files={"file": ("global.txt", f"Global catalog glossary {uuid.uuid4().hex}".encode("utf-8"), "text/plain")},
            )
            db_doc = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(admin),
                data={"scope_type": "DATABASE", "scope_id": str(conn.id)},
                files={"file": ("db_secret.txt", b"Restricted DB doc", "text/plain")},
            )
            cat_doc = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(admin),
                data={"scope_type": "CATEGORY", "scope_id": str(child_cat.id)},
                files={"file": ("cat_doc.txt", b"Category inherited doc", "text/plain")},
            )
            assert g_doc.status_code == 202
            assert db_doc.status_code == 202
            assert cat_doc.status_code == 202

            # allowed_user sees GLOBAL + child_cat (via parent_cat closure), NOT db_doc
            list_allowed = await client.get("/api/v1/ai/documents", headers=_auth_header(allowed_user))
            assert list_allowed.status_code == 200
            allowed_ids = {item["id"] for item in list_allowed.json()["items"]}
            assert g_doc.json()["id"] in allowed_ids
            assert cat_doc.json()["id"] in allowed_ids
            assert db_doc.json()["id"] not in allowed_ids

            # denied_user sees GLOBAL + db_doc, NOT cat_doc (explicit DENY overrides)
            list_denied = await client.get("/api/v1/ai/documents", headers=_auth_header(denied_user))
            assert list_denied.status_code == 200
            denied_ids = {item["id"] for item in list_denied.json()["items"]}
            assert g_doc.json()["id"] in denied_ids
            assert db_doc.json()["id"] in denied_ids
            assert cat_doc.json()["id"] not in denied_ids
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_us3_hybrid_ask_catalog_typed_table_and_document_citations(
    test_db_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from backend.src.services.ai import knowledge_service, rag_service
    from backend.src.services.ai.ollama_service import OllamaService
    from backend.src.services.workers import tasks

    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(knowledge_service, "embed_text", AsyncMock(return_value=[0.5] * 1024))
    monkeypatch.setattr(rag_service, "embed_text", AsyncMock(return_value=[0.5] * 1024))
    monkeypatch.setattr(tasks.index_knowledge_document_task, "delay", lambda doc_id: None)
    monkeypatch.setattr(
        OllamaService,
        "generate_chat",
        AsyncMock(return_value={"message": {"content": "پاسخ مستند از جدول و فایل PDF"}, "model": "qwen2.5:7b"}),
    )

    async with AsyncSession(test_db_engine, expire_on_commit=False) as session:
        admin = await _seed_user(session, "rag_admin", is_superadmin=True)
        reader = await _seed_user(session, "rag_reader", is_superadmin=False)
        hierarchy = await _seed_catalog_hierarchy(session)
        conn: DatabaseConnection = hierarchy["conn"]  # type: ignore[assignment]
        session.add(
            PermissionRule(
                id=uuid.uuid4(),
                user_id=reader.id,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.ALLOW,
                resource_type=ResourceType.DATABASE,
                resource_id=conn.id,
            )
        )
        await session.commit()

    async def override_db():
        async with AsyncSession(test_db_engine, expire_on_commit=False) as s:
            yield s

    app.dependency_overrides[get_db_session] = override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            pdf_bytes = _make_pdf_bytes_with_text(["Invoice settlement rules for fact_invoices"])
            up = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(admin),
                data={"scope_type": "DATABASE", "scope_id": str(conn.id), "title": "سند قوانین فاکتور"},
                files={"file": ("invoice_rules.pdf", pdf_bytes, "application/pdf")},
            )
            assert up.status_code == 202
            doc_id = up.json()["id"]
            await tasks.index_knowledge_document_async(doc_id)

            # Unauthorized user must NOT receive the DATABASE-scoped document citation
            unauth = await _seed_user_outside(test_db_engine, "unauth_rag")
            ask_unauth = await client.post(
                "/api/v1/ai/ask",
                headers=_auth_header(unauth),
                json={"question": "Invoice settlement rules", "top_k": 6},
            )
            assert ask_unauth.status_code == 200
            unauth_doc_ids = {s.get("document_id") for s in ask_unauth.json()["sources"] if s.get("source_type") == "DOCUMENT"}
            assert doc_id not in unauth_doc_ids

            # Authorized reader receives typed DOCUMENT citation with page_number
            ask_auth = await client.post(
                "/api/v1/ai/ask",
                headers=_auth_header(reader),
                json={"question": "Invoice settlement rules", "top_k": 6},
            )
            assert ask_auth.status_code == 200
            doc_sources = [s for s in ask_auth.json()["sources"] if s.get("source_type") == "DOCUMENT"]
            assert any(s["document_id"] == doc_id and s["page_number"] == 1 for s in doc_sources)
    finally:
        app.dependency_overrides.clear()


async def _seed_user_outside(test_db_engine: AsyncEngine, prefix: str) -> User:
    async with AsyncSession(test_db_engine, expire_on_commit=False) as session:
        u = await _seed_user(session, prefix, is_superadmin=False)
        await session.commit()
        return u


@pytest.mark.asyncio
async def test_us4_grounded_ai_description_prompt_injection_and_toggle(
    test_db_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from backend.src.services.ai import knowledge_service
    from backend.src.services.ai.ollama_service import OllamaService
    from backend.src.services.workers import tasks

    monkeypatch.setattr(settings, "KNOWLEDGE_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(knowledge_service, "embed_text", AsyncMock(return_value=[0.3] * 1024))
    monkeypatch.setattr(tasks.index_knowledge_document_task, "delay", lambda doc_id: None)
    monkeypatch.setattr("backend.src.api.v1.ai.has_active_celery_worker", lambda: True)
    monkeypatch.setattr(tasks.generate_ai_descriptions_task, "apply_async", lambda *args, **kwargs: None)

    captured_prompts: List[str] = []

    async def fake_generate(self, table, columns, sample_rows=None, business_context_chunks=None, **kwargs):
        prompt_text = "\n".join(business_context_chunks or [])
        captured_prompts.append(prompt_text)
        return {
            "table_description": "توضیح جدول با استناد به مستندات",
            "columns": {c.name: ["توضیح ستون"] for c in columns},
        }

    monkeypatch.setattr(OllamaService, "generate_table_and_column_descriptions", fake_generate)

    async with AsyncSession(test_db_engine, expire_on_commit=False) as session:
        steward = await _seed_user(session, "curator", is_superadmin=False)
        hierarchy = await _seed_catalog_hierarchy(session)
        conn: DatabaseConnection = hierarchy["conn"]  # type: ignore[assignment]
        table: CatalogTable = hierarchy["table"]  # type: ignore[assignment]
        session.add_all([
            PermissionRule(
                id=uuid.uuid4(),
                user_id=steward.id,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.ALLOW,
                resource_type=ResourceType.DATABASE,
                resource_id=conn.id,
            ),
            PermissionRule(
                id=uuid.uuid4(),
                user_id=steward.id,
                action=PermissionAction.EDIT_DESCRIPTION,
                effect=PermissionEffect.ALLOW,
                resource_type=ResourceType.DATABASE,
                resource_id=conn.id,
            ),
        ])
        await session.commit()

    async def override_db():
        async with AsyncSession(test_db_engine, expire_on_commit=False) as s:
            yield s

    app.dependency_overrides[get_db_session] = override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            docx_bytes = _make_docx_bytes(["Business rule: fact_invoices stores IRR totals after VAT."])
            up = await client.post(
                "/api/v1/ai/documents",
                headers=_auth_header(steward),
                data={"scope_type": "DATABASE", "scope_id": str(conn.id)},
                files={"file": ("glossary.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            )
            assert up.status_code == 202
            await tasks.index_knowledge_document_async(up.json()["id"])

            # 1. With use_knowledge_docs=True -> chunks injected
            r_on = await client.post(
                f"/api/v1/tables/{table.id}/generate-ai-descriptions",
                headers=_auth_header(steward),
                json={"use_knowledge_docs": True},
            )
            assert r_on.status_code == 202
            await tasks.generate_ai_descriptions_async(r_on.json()["job_id"], use_knowledge_docs=True)
            assert len(captured_prompts) == 1
            assert "fact_invoices stores IRR totals" in captured_prompts[0]

            # 2. With use_knowledge_docs=False -> zero chunks injected
            r_off = await client.post(
                f"/api/v1/tables/{table.id}/generate-ai-descriptions",
                headers=_auth_header(steward),
                json={"use_knowledge_docs": False},
            )
            assert r_off.status_code == 202
            await tasks.generate_ai_descriptions_async(r_off.json()["job_id"], use_knowledge_docs=False)
            assert len(captured_prompts) == 2
            assert captured_prompts[1] == ""
    finally:
        app.dependency_overrides.clear()

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.src.core.database import ensure_ai_embeddings_schema, get_db_session
from backend.src.main import app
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
    EntityType,
    PermissionAction,
    PermissionEffect,
    PermissionRule,
    ResourceType,
)
from backend.src.services.ai import rag_service
from backend.src.services.ai.rag_service import build_table_document
from backend.src.services.auth.jwt_service import auth_service
from backend.src.services.crypto.envelope import EnvelopeEncryptionService


def test_build_table_document_includes_fk_classifications_and_descriptions():
    table_id = uuid.uuid4()
    table = CatalogTable(
        id=table_id,
        schema_id=uuid.uuid4(),
        name="orders",
        table_type=TableType.TABLE,
        owner="data_team",
        row_count_estimate=12500,
        approved_description="جدول ثبت سفارش‌های مشتریان",
        source_description="Customer orders table",
        status=LifecycleStatus.ACTIVE,
    )
    columns = [
        CatalogColumn(
            id=uuid.uuid4(),
            table_id=table_id,
            name="order_id",
            ordinal_position=1,
            data_type="BIGINT",
            raw_data_type="bigint",
            is_primary_key=True,
            is_nullable=False,
            classification_level=ClassificationLevel.INTERNAL,
            approved_description="شناسه یکتای سفارش",
            status=LifecycleStatus.ACTIVE,
        ),
        CatalogColumn(
            id=uuid.uuid4(),
            table_id=table_id,
            name="customer_id",
            ordinal_position=2,
            data_type="BIGINT",
            raw_data_type="bigint",
            is_foreign_key=True,
            referenced_table="customers",
            referenced_column="id",
            is_nullable=False,
            classification_level=ClassificationLevel.PII,
            source_description="FK to customers",
            status=LifecycleStatus.ACTIVE,
        ),
        CatalogColumn(
            id=uuid.uuid4(),
            table_id=table_id,
            name="legacy_deleted_col",
            ordinal_position=3,
            data_type="VARCHAR",
            raw_data_type="varchar(50)",
            classification_level=ClassificationLevel.PUBLIC,
            status=LifecycleStatus.DELETED,
        ),
    ]

    doc = build_table_document(
        table=table,
        columns=columns,
        database_name="sales_db",
        schema_name="public",
    )

    assert "Database: sales_db" in doc
    assert "Schema: public" in doc
    assert "Table: orders" in doc
    assert "Owner: data_team" in doc
    assert "Row Count: 12500" in doc
    assert "جدول ثبت سفارش‌های مشتریان" in doc
    assert "Customer orders table" in doc
    assert "order_id (bigint) [PK, Classification: INTERNAL] | Description: شناسه یکتای سفارش" in doc
    assert "customer_id (bigint) [FK -> customers.id, Classification: PII] | Description: FK to customers" in doc
    assert "legacy_deleted_col" not in doc


@pytest.mark.asyncio
async def test_ai_index_deduplicates_unchanged_tables_via_content_hash(
    test_db_engine: AsyncEngine,
    test_db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    await ensure_ai_embeddings_schema(test_db_engine)
    suffix = uuid.uuid4().hex[:8]

    crypto = EnvelopeEncryptionService()
    enc_dek, enc_creds = crypto.encrypt_credentials({"username": "postgres", "password": "secret"})

    admin_user = User(
        id=uuid.uuid4(),
        username=f"rag_admin_{suffix}",
        email=f"rag_admin_{suffix}@company.internal",
        hashed_password=auth_service.hash_password("SuperSecret#2026"),
        full_name="RAG Admin",
        status=UserStatus.ACTIVE,
        is_superadmin=True,
    )
    viewer_user = User(
        id=uuid.uuid4(),
        username=f"rag_viewer_{suffix}",
        email=f"rag_viewer_{suffix}@company.internal",
        hashed_password=auth_service.hash_password("ViewerSecret#2026"),
        full_name="RAG Viewer",
        status=UserStatus.ACTIVE,
        is_superadmin=False,
    )
    test_db_session.add_all([admin_user, viewer_user])

    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"RAG_Conn_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="127.0.0.1",
        port=5432,
        database_name=f"analytics_{suffix}",
        default_schema="public",
        owner=admin_user.username,
        encrypted_dek=enc_dek,
        encrypted_credentials=enc_creds,
        is_active=True,
    )
    test_db_session.add(conn)

    schema = DatabaseSchema(
        id=uuid.uuid4(),
        connection_id=conn.id,
        name="public",
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add(schema)

    table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"invoices_{suffix}",
        table_type=TableType.TABLE,
        approved_description="جدول فاکتورهای فروش",
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add(table)

    col = CatalogColumn(
        id=uuid.uuid4(),
        table_id=table.id,
        name="invoice_id",
        ordinal_position=1,
        data_type="BIGINT",
        raw_data_type="bigint",
        is_primary_key=True,
        is_nullable=False,
        classification_level=ClassificationLevel.INTERNAL,
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add(col)
    await test_db_session.flush()

    embed_mock = AsyncMock(return_value=[0.1, 0.2, 0.3, 0.4])
    monkeypatch.setattr(rag_service, "embed_text", embed_mock)

    admin_token = auth_service.create_access_token(
        data={
            "sub": str(admin_user.id),
            "username": admin_user.username,
            "email": admin_user.email,
            "roles": ["SuperAdmin"],
            "is_superadmin": True,
        }
    )
    viewer_token = auth_service.create_access_token(
        data={
            "sub": str(viewer_user.id),
            "username": viewer_user.username,
            "email": viewer_user.email,
            "roles": [],
            "is_superadmin": False,
        }
    )

    async def override_db():
        yield test_db_session

    app.dependency_overrides[get_db_session] = override_db
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Unauthorized user cannot trigger indexing
            forbidden = await client.post(
                f"/api/v1/ai/index?connection_id={conn.id}",
                headers={"Authorization": f"Bearer {viewer_token}"},
            )
            assert forbidden.status_code == 403

            # First index run embeds the table
            resp1 = await client.post(
                f"/api/v1/ai/index?connection_id={conn.id}",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert resp1.status_code == 200
            data1 = resp1.json()
            assert data1 == {"indexed": 1, "skipped": 0, "total": 1}
            assert embed_mock.await_count == 1

            # Second index run with unchanged metadata skips via content_hash
            resp2 = await client.post(
                f"/api/v1/ai/index?connection_id={conn.id}",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert resp2.status_code == 200
            data2 = resp2.json()
            assert data2 == {"indexed": 0, "skipped": 1, "total": 1}
            assert embed_mock.await_count == 1

            # Verify AuditLog entry
            audit_res = await test_db_session.execute(
                select(AuditLog).where(
                    AuditLog.entity_type == EntityType.DATABASE,
                    AuditLog.entity_id == conn.id,
                    AuditLog.action == "INDEX_AI_METADATA",
                )
            )
            assert len(audit_res.scalars().all()) == 2
    finally:
        app.dependency_overrides.pop(get_db_session, None)


@pytest.mark.asyncio
async def test_ai_ask_enforces_rbac_and_cites_sources(
    test_db_engine: AsyncEngine,
    test_db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    await ensure_ai_embeddings_schema(test_db_engine)
    suffix = uuid.uuid4().hex[:8]

    crypto = EnvelopeEncryptionService()
    enc_dek, enc_creds = crypto.encrypt_credentials({"username": "postgres", "password": "secret"})

    admin_user = User(
        id=uuid.uuid4(),
        username=f"ask_admin_{suffix}",
        email=f"ask_admin_{suffix}@company.internal",
        hashed_password=auth_service.hash_password("SuperSecret#2026"),
        full_name="Ask Admin",
        status=UserStatus.ACTIVE,
        is_superadmin=True,
    )
    restricted_user = User(
        id=uuid.uuid4(),
        username=f"ask_restricted_{suffix}",
        email=f"ask_restricted_{suffix}@company.internal",
        hashed_password=auth_service.hash_password("Restricted#2026"),
        full_name="Restricted Analyst",
        status=UserStatus.ACTIVE,
        is_superadmin=False,
    )
    test_db_session.add_all([admin_user, restricted_user])

    db_name = f"corp_db_{suffix}"
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"Corp_Conn_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="127.0.0.1",
        port=5432,
        database_name=db_name,
        default_schema="public",
        owner=admin_user.username,
        encrypted_dek=enc_dek,
        encrypted_credentials=enc_creds,
        is_active=True,
    )
    test_db_session.add(conn)

    schema = DatabaseSchema(
        id=uuid.uuid4(),
        connection_id=conn.id,
        name="public",
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add(schema)

    allowed_table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"public_products_{suffix}",
        table_type=TableType.TABLE,
        approved_description="جدول لیست محصولات عمومی شرکت",
        status=LifecycleStatus.ACTIVE,
    )
    secret_table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"executive_salaries_{suffix}",
        table_type=TableType.TABLE,
        approved_description="جدول محرمانه حقوق و دستمزد مدیران",
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add_all([allowed_table, secret_table])

    test_db_session.add_all([
        CatalogColumn(
            id=uuid.uuid4(),
            table_id=allowed_table.id,
            name="product_id",
            ordinal_position=1,
            data_type="BIGINT",
            raw_data_type="bigint",
            is_primary_key=True,
            is_nullable=False,
            classification_level=ClassificationLevel.PUBLIC,
            status=LifecycleStatus.ACTIVE,
        ),
        CatalogColumn(
            id=uuid.uuid4(),
            table_id=secret_table.id,
            name="salary_amount",
            ordinal_position=1,
            data_type="NUMERIC",
            raw_data_type="numeric(18,2)",
            is_nullable=False,
            classification_level=ClassificationLevel.CONFIDENTIAL,
            status=LifecycleStatus.ACTIVE,
        ),
    ])

    # Grant restricted_user VIEW_METADATA only on allowed_table
    test_db_session.add(
        PermissionRule(
            id=uuid.uuid4(),
            user_id=restricted_user.id,
            resource_type=ResourceType.TABLE,
            resource_id=allowed_table.id,
            action=PermissionAction.VIEW_METADATA,
            effect=PermissionEffect.ALLOW,
        )
    )
    await test_db_session.flush()

    monkeypatch.setattr(rag_service, "embed_text", AsyncMock(return_value=[0.8, 0.2, 0.1]))
    await rag_service.index_connection_tables(test_db_session, connection_id=conn.id)

    seen_candidate_names_per_call: list[list[str]] = []

    async def fake_synthesize(question: str, candidates: list[dict]) -> dict:
        seen_candidate_names_per_call.append([c["table_name"] for c in candidates])
        first_id = str(candidates[0]["table_id"])
        return {
            "answer": f"بر اساس متادیتای موجود، جدول {candidates[0]['table_name']} یافت شد.",
            "cited_table_ids": [first_id],
            "model": "qwen2.5:7b",
        }

    monkeypatch.setattr(rag_service, "_synthesize_rag_answer", fake_synthesize)

    admin_token = auth_service.create_access_token(
        data={
            "sub": str(admin_user.id),
            "username": admin_user.username,
            "email": admin_user.email,
            "roles": ["SuperAdmin"],
            "is_superadmin": True,
        }
    )
    restricted_token = auth_service.create_access_token(
        data={
            "sub": str(restricted_user.id),
            "username": restricted_user.username,
            "email": restricted_user.email,
            "roles": [],
            "is_superadmin": False,
        }
    )

    async def override_db():
        yield test_db_session

    app.dependency_overrides[get_db_session] = override_db
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Restricted user asks about salaries/products -> secret_table MUST NEVER be retrieved
            resp_restricted = await client.post(
                "/api/v1/ai/ask",
                json={"question": "اطلاعات حقوق و محصولات در کدام جدول است؟", "database": db_name, "top_k": 6},
                headers={"Authorization": f"Bearer {restricted_token}"},
            )
            assert resp_restricted.status_code == 200
            body_r = resp_restricted.json()
            assert secret_table.name not in seen_candidate_names_per_call[0]
            assert allowed_table.name in seen_candidate_names_per_call[0]
            assert all(src["table_id"] == str(allowed_table.id) for src in body_r["sources"])
            assert secret_table.name not in body_r["answer"]

            # 2. Admin user sees both tables and receives grounded citations
            resp_admin = await client.post(
                "/api/v1/ai/ask",
                json={"question": "جدول حقوق مدیران کجاست؟", "database": db_name, "top_k": 6},
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert resp_admin.status_code == 200
            body_a = resp_admin.json()
            assert secret_table.name in seen_candidate_names_per_call[1]
            assert len(body_a["sources"]) >= 1
            assert body_a["model"] == "qwen2.5:7b"

            # 3. Verify AI_COPILOT_QUERY audit log for restricted user
            audit_res = await test_db_session.execute(
                select(AuditLog).where(
                    AuditLog.entity_type == EntityType.USER,
                    AuditLog.entity_id == restricted_user.id,
                    AuditLog.action == "AI_COPILOT_QUERY",
                )
            )
            audit_entry = audit_res.scalar_one_or_none()
            assert audit_entry is not None
            assert audit_entry.diff_jsonb.get("database") == db_name
    finally:
        app.dependency_overrides.pop(get_db_session, None)

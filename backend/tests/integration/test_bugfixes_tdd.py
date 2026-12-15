from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext, get_current_user
from backend.src.core.config import settings
from backend.src.core.database import get_db_session
from backend.src.services.crypto.envelope import EnvelopeEncryptionService
from backend.src.main import app
from backend.src.models.async_jobs import AsyncJob, AsyncJobStatus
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
from backend.src.services.ai.ollama_service import OllamaService
from backend.src.services.catalog.search_service import search_service


@pytest.mark.asyncio
async def test_search_service_excludes_tables_in_deleted_schema(
    test_db_session: AsyncSession,
):
    suffix = uuid.uuid4().hex[:8]
    crypto = EnvelopeEncryptionService()
    enc_dek, enc_creds = crypto.encrypt_credentials({"username": "u", "password": "p"})

    admin = User(
        id=uuid.uuid4(),
        username=f"search_admin_{suffix}",
        email=f"search_admin_{suffix}@company.internal",
        hashed_password="x",
        full_name="Search Admin",
        status=UserStatus.ACTIVE,
        is_superadmin=True,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"conn_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="127.0.0.1",
        port=5432,
        database_name=f"db_{suffix}",
        default_schema="public",
        owner=admin.username,
        encrypted_dek=enc_dek,
        encrypted_credentials=enc_creds,
        is_active=True,
    )
    active_schema = DatabaseSchema(
        id=uuid.uuid4(),
        connection_id=conn.id,
        name=f"active_sch_{suffix}",
        status=LifecycleStatus.ACTIVE,
    )
    deleted_schema = DatabaseSchema(
        id=uuid.uuid4(),
        connection_id=conn.id,
        name=f"deleted_sch_{suffix}",
        status=LifecycleStatus.DELETED,
    )
    tbl_active = CatalogTable(
        id=uuid.uuid4(),
        schema_id=active_schema.id,
        name=f"tbl_active_{suffix}",
        table_type=TableType.TABLE,
        status=LifecycleStatus.ACTIVE,
    )
    tbl_in_deleted_schema = CatalogTable(
        id=uuid.uuid4(),
        schema_id=deleted_schema.id,
        name=f"tbl_orphan_{suffix}",
        table_type=TableType.TABLE,
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add_all([admin, conn, active_schema, deleted_schema, tbl_active, tbl_in_deleted_schema])
    await test_db_session.flush()

    user_ctx = UserContext(user=admin, role_ids=[], is_superadmin=True, group_ids=[])
    hits, _ = await search_service.search(
        session=test_db_session,
        user_ctx=user_ctx,
        query="",
        database_name=conn.name,
        include_deleted=False,
    )
    hit_ids = {str(h["id"]) for h in hits}
    assert str(tbl_active.id) in hit_ids
    assert str(tbl_in_deleted_schema.id) not in hit_ids


@pytest.mark.asyncio
async def test_generate_ai_descriptions_dev_fallback_and_prod_503(
    test_db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    suffix = uuid.uuid4().hex[:8]
    crypto = EnvelopeEncryptionService()
    enc_dek, enc_creds = crypto.encrypt_credentials({"username": "u", "password": "p"})

    admin = User(
        id=uuid.uuid4(),
        username=f"ai_dev_admin_{suffix}",
        email=f"ai_dev_admin_{suffix}@company.internal",
        hashed_password="x",
        full_name="AI Dev Admin",
        status=UserStatus.ACTIVE,
        is_superadmin=True,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"ai_conn_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="127.0.0.1",
        port=5432,
        database_name="core_db",
        default_schema="public",
        owner=admin.username,
        encrypted_dek=enc_dek,
        encrypted_credentials=enc_creds,
        is_active=True,
    )
    schema = DatabaseSchema(
        id=uuid.uuid4(),
        connection_id=conn.id,
        name="public",
        status=LifecycleStatus.ACTIVE,
    )
    table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"ai_tbl_{suffix}",
        table_type=TableType.TABLE,
        status=LifecycleStatus.ACTIVE,
    )
    col = CatalogColumn(
        id=uuid.uuid4(),
        table_id=table.id,
        name="id",
        ordinal_position=1,
        data_type="BIGINT",
        raw_data_type="bigint",
        is_primary_key=True,
        is_nullable=False,
        classification_level=ClassificationLevel.INTERNAL,
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add_all([admin, conn, schema, table, col])
    await test_db_session.flush()

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=admin, role_ids=[], is_superadmin=True, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user

    monkeypatch.setattr(
        OllamaService,
        "generate_table_and_column_descriptions",
        AsyncMock(return_value={"table_description": "شرح جدول", "columns": {"id": ["شناسه"]}}),
    )

    try:
        # 1. Production mode with no Celery worker -> strict 503
        monkeypatch.setattr(settings, "ENVIRONMENT", "production")
        with patch("backend.src.api.v1.ai.has_active_celery_worker", return_value=False):
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                prod_resp = await client.post(f"/api/v1/tables/{table.id}/generate-ai-descriptions")
                assert prod_resp.status_code == 503

        # 2. Development mode with no Celery worker -> 202 + BackgroundTasks fallback
        monkeypatch.setattr(settings, "ENVIRONMENT", "development")
        with patch("backend.src.api.v1.ai.has_active_celery_worker", return_value=False), \
             patch("backend.src.api.v1.ai.generate_ai_descriptions_async", new_callable=AsyncMock) as mock_bg:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                dev_resp = await client.post(f"/api/v1/tables/{table.id}/generate-ai-descriptions")
                assert dev_resp.status_code == 202
                body = dev_resp.json()
                assert body["status"] == "PENDING"
                mock_bg.assert_awaited_once_with(body["job_id"], use_knowledge_docs=True)
    finally:
        app.dependency_overrides.clear()

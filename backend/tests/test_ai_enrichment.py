from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.core.database import get_db_session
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
from backend.src.models.rbac import EntityType
from backend.src.services.ai.ollama_service import (
    MASKED_PII_VALUE,
    MAX_SAMPLE_STRING_LENGTH,
    OllamaService,
    sanitize_sample_rows,
)
from backend.src.services.auth.jwt_service import auth_service
from backend.src.services.crypto.envelope import EnvelopeEncryptionService


def _make_col(name: str, classification: ClassificationLevel = ClassificationLevel.INTERNAL) -> CatalogColumn:
    return CatalogColumn(
        id=uuid.uuid4(),
        table_id=uuid.uuid4(),
        name=name,
        ordinal_position=1,
        data_type="VARCHAR",
        raw_data_type="varchar(255)",
        classification_level=classification,
    )


def test_sanitize_sample_rows_masks_pii_confidential_and_sensitive_names():
    columns = [
        _make_col("id", ClassificationLevel.PUBLIC),
        _make_col("full_name", ClassificationLevel.PII),
        _make_col("salary_band", ClassificationLevel.CONFIDENTIAL),
        _make_col("national_code", ClassificationLevel.INTERNAL),
        _make_col("mobile", ClassificationLevel.PUBLIC),
        _make_col("password", ClassificationLevel.INTERNAL),
        _make_col("notes", ClassificationLevel.PUBLIC),
    ]
    long_note = "A" * 180
    sample_rows = [
        {
            "id": 101,
            "full_name": "Ali Rezaei",
            "salary_band": "L5",
            "national_code": "0012345678",
            "mobile": "09120001122",
            "password": "hashed_pw_value",
            "notes": long_note,
        }
    ]

    sanitized = sanitize_sample_rows(columns, sample_rows)
    assert len(sanitized) == 1
    row = sanitized[0]

    assert row["id"] == 101
    assert row["full_name"] == MASKED_PII_VALUE
    assert row["salary_band"] == MASKED_PII_VALUE
    assert row["national_code"] == MASKED_PII_VALUE
    assert row["mobile"] == MASKED_PII_VALUE
    assert row["password"] == MASKED_PII_VALUE
    assert len(row["notes"]) == MAX_SAMPLE_STRING_LENGTH
    assert row["notes"].endswith("...")


@pytest.mark.asyncio
async def test_generate_ai_descriptions_endpoint_rbac_and_audit(
    test_db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    suffix = uuid.uuid4().hex[:8]
    crypto = EnvelopeEncryptionService()
    enc_dek, enc_creds = crypto.encrypt_credentials({"username": "postgres", "password": "secret"})

    admin_user = User(
        id=uuid.uuid4(),
        username=f"ai_admin_{suffix}",
        email=f"ai_admin_{suffix}@company.internal",
        hashed_password=auth_service.hash_password("SuperSecret#2026"),
        full_name="AI Admin",
        status=UserStatus.ACTIVE,
        is_superadmin=True,
    )
    unprivileged_user = User(
        id=uuid.uuid4(),
        username=f"ai_viewer_{suffix}",
        email=f"ai_viewer_{suffix}@company.internal",
        hashed_password=auth_service.hash_password("ViewerSecret#2026"),
        full_name="AI Viewer",
        status=UserStatus.ACTIVE,
        is_superadmin=False,
    )
    test_db_session.add_all([admin_user, unprivileged_user])

    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"AI_Test_Conn_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="127.0.0.1",
        port=5432,
        database_name="core_banking",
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
        name=f"customers_{suffix}",
        table_type=TableType.TABLE,
        approved_description="Existing Approved Table Desc",
        description_source="ADMIN_MANUAL",
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add(table)

    col1 = CatalogColumn(
        id=uuid.uuid4(),
        table_id=table.id,
        name="customer_id",
        ordinal_position=1,
        data_type="BIGINT",
        raw_data_type="bigint",
        is_primary_key=True,
        is_nullable=False,
        approved_description="Existing Approved Col Desc",
        description_source="ADMIN_MANUAL",
        classification_level=ClassificationLevel.INTERNAL,
        status=LifecycleStatus.ACTIVE,
    )
    col2 = CatalogColumn(
        id=uuid.uuid4(),
        table_id=table.id,
        name="national_code",
        ordinal_position=2,
        data_type="VARCHAR",
        raw_data_type="varchar(10)",
        is_nullable=False,
        classification_level=ClassificationLevel.PII,
        status=LifecycleStatus.ACTIVE,
    )
    test_db_session.add_all([col1, col2])
    await test_db_session.flush()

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
            "sub": str(unprivileged_user.id),
            "username": unprivileged_user.username,
            "email": unprivileged_user.email,
            "roles": [],
            "is_superadmin": False,
        }
    )

    mock_generate = AsyncMock(
        return_value={
            "table_description": "جدول اطلاعات پایه مشتریان بانک",
            "columns": {
                "customer_id": "شناسه یکتای مشتری",
                "national_code": "کد ملی ده رقمی مشتری",
            },
        }
    )
    monkeypatch.setattr(OllamaService, "generate_table_and_column_descriptions", mock_generate)
    monkeypatch.setattr(
        OllamaService,
        "check_health",
        AsyncMock(
            return_value={
                "available": True,
                "models": ["qwen2.5:7b"],
                "base_url": "http://127.0.0.1:11434",
                "configured_model": "qwen2.5:7b",
            }
        ),
    )

    async def override_db():
        yield test_db_session

    app.dependency_overrides[get_db_session] = override_db
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Health endpoint check
            health_resp = await client.get(
                "/api/v1/ai/health",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert health_resp.status_code == 200
            assert health_resp.json()["available"] is True
            assert "qwen2.5:7b" in health_resp.json()["models"]

            # 2. Unauthorized user gets 403 Forbidden
            forbidden_resp = await client.post(
                f"/api/v1/tables/{table.id}/generate-ai-descriptions",
                headers={"Authorization": f"Bearer {viewer_token}"},
            )
            assert forbidden_resp.status_code == 403

            # 3. Authorized user generates AI descriptions without overwriting approved_description
            ok_resp = await client.post(
                f"/api/v1/tables/{table.id}/generate-ai-descriptions",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert ok_resp.status_code == 200
            body = ok_resp.json()

            assert body["ai_suggested_description"] == "جدول اطلاعات پایه مشتریان بانک"
            assert body["approved_description"] == "Existing Approved Table Desc"

            cols_by_name = {c["name"]: c for c in body["columns"]}
            assert cols_by_name["customer_id"]["ai_suggested_description"] == "شناسه یکتای مشتری"
            assert cols_by_name["customer_id"]["approved_description"] == "Existing Approved Col Desc"
            assert cols_by_name["national_code"]["ai_suggested_description"] == "کد ملی ده رقمی مشتری"
            assert cols_by_name["national_code"]["approved_description"] is None

            # 4. AuditLog entry created
            audit_stmt = select(AuditLog).where(
                AuditLog.entity_type == EntityType.TABLE,
                AuditLog.entity_id == table.id,
                AuditLog.action == "GENERATE_AI_DESCRIPTIONS",
            )
            audit_res = await test_db_session.execute(audit_stmt)
            audit_entry = audit_res.scalar_one_or_none()
            assert audit_entry is not None
            assert audit_entry.actor_id == admin_user.id
            assert audit_entry.diff_jsonb.get("columns_updated_count") == 2
    finally:
        app.dependency_overrides.pop(get_db_session, None)

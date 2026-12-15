import uuid
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.main import app
from backend.src.models.audit import AuditLog
from backend.src.models.connections import (
    DatabaseConnection,
    DatabaseEngine,
    DbUserAnnotation,
)
from backend.src.models.identity import User, UserStatus
from backend.src.models.rbac import (
    EntityType,
    PermissionAction,
    PermissionEffect,
    PermissionRule,
    ResourceType,
)
from backend.src.services.auth.jwt_service import auth_service
from backend.src.services.crypto.envelope import EnvelopeEncryptionService


class _FakeConnector:
    def __init__(self, users_raw):
        self._users_raw = users_raw

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def extract_database_users(self):
        return self._users_raw


def _make_connection(
    *,
    host: str = "10.0.1.25",
    port: int = 5432,
    assigned_expert_id=None,
    assigned_expert_name=None,
    assigned_at=None,
) -> DatabaseConnection:
    crypto = EnvelopeEncryptionService()
    enc_dek, enc_creds = crypto.encrypt_credentials(
        {"username": "pg_admin", "password": "secret"}
    )
    return DatabaseConnection(
        id=uuid.uuid4(),
        name=f"GovPG_{uuid.uuid4().hex[:6]}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host=host,
        port=port,
        database_name="analytics_db",
        owner="data_platform",
        kek_version=1,
        encrypted_dek=enc_dek,
        encrypted_credentials=enc_creds,
        assigned_expert_id=assigned_expert_id,
        assigned_expert_name=assigned_expert_name,
        assigned_at=assigned_at,
    )


async def _create_user(
    db: AsyncSession,
    *,
    is_superadmin: bool = False,
    grant_manage_db_users: bool = False,
    full_name: str = "Test User",
) -> tuple[User, dict[str, str]]:
    user = User(
        id=uuid.uuid4(),
        username=f"user_{uuid.uuid4().hex[:8]}",
        email=f"user_{uuid.uuid4().hex[:8]}@test.local",
        full_name=full_name,
        hashed_password=auth_service.hash_password("Password123!"),
        status=UserStatus.ACTIVE,
        is_superadmin=is_superadmin,
    )
    db.add(user)
    await db.flush()

    if grant_manage_db_users:
        rule = PermissionRule(
            id=uuid.uuid4(),
            user_id=user.id,
            resource_type=ResourceType.GLOBAL,
            action=PermissionAction.MANAGE_DB_USERS,
            effect=PermissionEffect.ALLOW,
        )
        db.add(rule)

    await db.commit()
    token = auth_service.create_access_token(
        {"sub": str(user.id), "username": user.username}
    )
    return user, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_get_db_users_rbac_enforced(test_db_session: AsyncSession):
    _, no_perm_headers = await _create_user(
        test_db_session, is_superadmin=False, grant_manage_db_users=False
    )
    conn = _make_connection()
    test_db_session.add(conn)
    await test_db_session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get(
            f"/api/v1/connections/{conn.id}/db-users", headers=no_perm_headers
        )
        assert resp.status_code == 403


@pytest.mark.asyncio
async def test_get_db_users_returns_server_info_assignment_and_merged_descriptions(
    test_db_session: AsyncSession,
):
    expert, headers = await _create_user(
        test_db_session,
        grant_manage_db_users=True,
        full_name="علی رضایی",
    )
    assigned_dt = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)
    conn = _make_connection(
        host="10.20.30.40",
        port=5433,
        assigned_expert_id=expert.id,
        assigned_expert_name="علی رضایی",
        assigned_at=assigned_dt,
    )
    test_db_session.add(conn)
    await test_db_session.flush()

    annotation = DbUserAnnotation(
        id=uuid.uuid4(),
        connection_id=conn.id,
        db_username="etl_reader",
        description="حساب سرویس ETL شبانه",
        updated_by_id=expert.id,
    )
    test_db_session.add(annotation)
    await test_db_session.commit()

    fake_users = [
        {
            "oid": "16384",
            "username": "etl_reader",
            "can_login": True,
            "is_superuser": False,
            "can_create_db": False,
            "can_create_role": False,
            "connection_limit": -1,
            "valid_until": None,
            "member_of_roles": ["readonly_role"],
            "active_sessions": 2,
        },
        {
            "oid": "16385",
            "username": "postgres",
            "can_login": True,
            "is_superuser": True,
            "can_create_db": True,
            "can_create_role": True,
            "connection_limit": -1,
            "valid_until": None,
            "member_of_roles": [],
            "active_sessions": 1,
        },
    ]

    with patch(
        "backend.src.api.v1.db_users.default_connector_registry.create_connector",
        return_value=_FakeConnector(fake_users),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.get(
                f"/api/v1/connections/{conn.id}/db-users", headers=headers
            )

    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body, dict)
    assert body["connection_id"] == str(conn.id)
    assert body["server_host"] == "10.20.30.40"
    assert body["server_port"] == 5433
    assert body["engine_type"] == "POSTGRESQL"
    assert body["database_name"] == "analytics_db"
    assert body["assigned_expert_id"] == str(expert.id)
    assert body["assigned_expert_name"] == "علی رضایی"
    assert body["assigned_at"] is not None

    users_by_name = {u["username"]: u for u in body["users"]}
    assert users_by_name["etl_reader"]["description"] == "حساب سرویس ETL شبانه"
    assert users_by_name["postgres"]["description"] is None


@pytest.mark.asyncio
async def test_patch_assignment_rbac_enforced(test_db_session: AsyncSession):
    _, no_perm_headers = await _create_user(
        test_db_session, is_superadmin=False, grant_manage_db_users=False
    )
    conn = _make_connection()
    test_db_session.add(conn)
    await test_db_session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.patch(
            f"/api/v1/connections/{conn.id}/assignment",
            json={"assigned_expert_name": "کارشناس تست"},
            headers=no_perm_headers,
        )
        assert resp.status_code == 403


@pytest.mark.asyncio
async def test_patch_assignment_lifecycle_persistence_and_audit_logs(
    test_db_session: AsyncSession,
):
    admin, headers = await _create_user(
        test_db_session, grant_manage_db_users=True, full_name="مدیر سیستم"
    )
    expert, _ = await _create_user(
        test_db_session, grant_manage_db_users=False, full_name="سارا احمدی"
    )
    conn = _make_connection()
    test_db_session.add(conn)
    await test_db_session.commit()
    conn_id = conn.id
    admin_id = admin.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        # 1. Assign catalog user without explicit name/date -> auto-populates name & defaults date
        resp1 = await client.patch(
            f"/api/v1/connections/{conn.id}/assignment",
            json={"assigned_expert_id": str(expert.id)},
            headers=headers,
        )
        assert resp1.status_code == 200
        d1 = resp1.json()
        assert d1["assigned_expert_id"] == str(expert.id)
        assert d1["assigned_expert_name"] == "سارا احمدی"
        assert d1["assigned_at"] is not None

        # 2. Update to custom free-text expert with explicit date
        explicit_dt = "2026-12-10T08:30:00Z"
        resp2 = await client.patch(
            f"/api/v1/connections/{conn.id}/assignment",
            json={
                "assigned_expert_id": None,
                "assigned_expert_name": "مهندس محمدی",
                "assigned_at": explicit_dt,
            },
            headers=headers,
        )
        assert resp2.status_code == 200
        d2 = resp2.json()
        assert d2["assigned_expert_id"] is None
        assert d2["assigned_expert_name"] == "مهندس محمدی"
        assert d2["assigned_at"].startswith("2026-12-10T08:30:00")

        # 3. Unassign -> clears all three fields
        resp3 = await client.patch(
            f"/api/v1/connections/{conn.id}/assignment",
            json={"assigned_expert_id": None, "assigned_expert_name": None},
            headers=headers,
        )
        assert resp3.status_code == 200
        d3 = resp3.json()
        assert d3["assigned_expert_id"] is None
        assert d3["assigned_expert_name"] is None
        assert d3["assigned_at"] is None

    # Verify DB state and immutable AuditLog entries with old/new diffs
    test_db_session.expire_all()
    refreshed_conn = await test_db_session.get(DatabaseConnection, conn_id)
    assert refreshed_conn is not None
    assert refreshed_conn.assigned_expert_id is None
    assert refreshed_conn.assigned_expert_name is None
    assert refreshed_conn.assigned_at is None

    logs_res = await test_db_session.execute(
        select(AuditLog)
        .where(
            AuditLog.entity_type == EntityType.DATABASE,
            AuditLog.entity_id == conn_id,
            AuditLog.action == "UPDATE_DB_EXPERT_ASSIGNMENT",
        )
        .order_by(AuditLog.created_at.asc())
    )
    logs = logs_res.scalars().all()
    assert len(logs) == 3
    assert logs[0].actor_id == admin_id
    assert logs[0].diff_jsonb["old"]["assigned_expert_name"] is None
    assert logs[0].diff_jsonb["new"]["assigned_expert_name"] == "سارا احمدی"
    assert logs[1].diff_jsonb["old"]["assigned_expert_name"] == "سارا احمدی"
    assert logs[1].diff_jsonb["new"]["assigned_expert_name"] == "مهندس محمدی"
    assert logs[2].diff_jsonb["old"]["assigned_expert_name"] == "مهندس محمدی"
    assert logs[2].diff_jsonb["new"]["assigned_expert_name"] is None


@pytest.mark.asyncio
async def test_patch_db_user_description_rbac_enforced(test_db_session: AsyncSession):
    _, no_perm_headers = await _create_user(
        test_db_session, is_superadmin=False, grant_manage_db_users=False
    )
    conn = _make_connection()
    test_db_session.add(conn)
    await test_db_session.commit()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.patch(
            f"/api/v1/connections/{conn.id}/db-users/etl_reader/description",
            json={"description": "توضیح تستی"},
            headers=no_perm_headers,
        )
        assert resp.status_code == 403


@pytest.mark.asyncio
async def test_patch_db_user_description_upsert_merge_and_audit_diff(
    test_db_session: AsyncSession,
):
    admin, headers = await _create_user(
        test_db_session, grant_manage_db_users=True, full_name="ادمین دیتابیس"
    )
    conn = _make_connection()
    test_db_session.add(conn)
    await test_db_session.commit()
    conn_id = conn.id
    admin_id = admin.id

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        # 1. Insert new annotation
        r1 = await client.patch(
            f"/api/v1/connections/{conn_id}/db-users/etl_reader/description",
            json={"description": "حساب سرویس ETL"},
            headers=headers,
        )
        assert r1.status_code == 200
        assert r1.json()["description"] == "حساب سرویس ETL"

        # 2. Update existing annotation (upsert)
        r2 = await client.patch(
            f"/api/v1/connections/{conn_id}/db-users/etl_reader/description",
            json={"description": "حساب سرویس ETL به‌روزرسانی شده"},
            headers=headers,
        )
        assert r2.status_code == 200
        assert r2.json()["description"] == "حساب سرویس ETL به‌روزرسانی شده"

        # 3. Verify GET /db-users merges updated description
        fake_users = [
            {
                "oid": "16384",
                "username": "etl_reader",
                "can_login": True,
                "is_superuser": False,
                "can_create_db": False,
                "can_create_role": False,
                "connection_limit": -1,
                "valid_until": None,
                "member_of_roles": [],
                "active_sessions": 0,
            }
        ]
        with patch(
            "backend.src.api.v1.db_users.default_connector_registry.create_connector",
            return_value=_FakeConnector(fake_users),
        ):
            r_get = await client.get(
                f"/api/v1/connections/{conn_id}/db-users", headers=headers
            )
        assert r_get.status_code == 200
        assert r_get.json()["users"][0]["description"] == "حساب سرویس ETL به‌روزرسانی شده"

        # 4. Clear description
        r3 = await client.patch(
            f"/api/v1/connections/{conn_id}/db-users/etl_reader/description",
            json={"description": "   "},
            headers=headers,
        )
        assert r3.status_code == 200
        assert r3.json()["description"] is None

    # Verify single annotation row & 3 immutable AuditLog entries with old/new diffs
    test_db_session.expire_all()
    ann_res = await test_db_session.execute(
        select(DbUserAnnotation).where(
            DbUserAnnotation.connection_id == conn_id,
            DbUserAnnotation.db_username == "etl_reader",
        )
    )
    anns = ann_res.scalars().all()
    assert len(anns) == 1
    assert anns[0].description is None

    logs_res = await test_db_session.execute(
        select(AuditLog)
        .where(
            AuditLog.entity_type == EntityType.DATABASE,
            AuditLog.entity_id == conn_id,
            AuditLog.action == "UPDATE_DB_USER_DESCRIPTION",
        )
        .order_by(AuditLog.created_at.asc())
    )
    logs = logs_res.scalars().all()
    assert len(logs) == 3
    assert logs[0].actor_id == admin_id
    assert logs[0].diff_jsonb["db_username"] == "etl_reader"
    assert logs[0].diff_jsonb["old"]["description"] is None
    assert logs[0].diff_jsonb["new"]["description"] == "حساب سرویس ETL"
    assert logs[1].diff_jsonb["old"]["description"] == "حساب سرویس ETL"
    assert logs[1].diff_jsonb["new"]["description"] == "حساب سرویس ETL به‌روزرسانی شده"
    assert logs[2].diff_jsonb["old"]["description"] == "حساب سرویس ETL به‌روزرسانی شده"
    assert logs[2].diff_jsonb["new"]["description"] is None

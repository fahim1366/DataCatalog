import uuid
import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext, get_current_user
from backend.src.core.database import get_db_session
from backend.src.core.ssrf import validate_target_host
from backend.src.main import app
from backend.src.models.identity import User, UserStatus
from backend.src.models.rbac import PermissionAction, PermissionEffect, PermissionRule, ResourceType


@pytest.mark.parametrize(
    "blocked_host",
    [
        "",
        "   ",
        "localhost",
        "LOCALHOST",
        "db.localhost",
        "127.0.0.1",
        "127.0.0.55",
        "::1",
        "169.254.169.254",
        "169.254.0.1",
        "fe80::1",
        "0.0.0.0",
        "::",
        "224.0.0.1",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "nonexistent.invalid.host.example",
    ],
)
def test_validate_target_host_blocks_unsafe_targets(blocked_host: str) -> None:
    with pytest.raises(HTTPException) as exc_info:
        validate_target_host(blocked_host)
    assert exc_info.value.status_code == 400


@pytest.mark.parametrize(
    "allowed_host",
    [
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.10",
        "8.8.8.8",
    ],
)
def test_validate_target_host_allows_rfc1918_and_public_ips(allowed_host: str) -> None:
    validate_target_host(allowed_host)


@pytest.mark.asyncio
async def test_connections_create_and_update_reject_ssrf_hosts(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    admin = User(
        id=uuid.uuid4(),
        username=f"ssrf_adm_{suffix}",
        email=f"ssrf_adm_{suffix}@example.com",
        hashed_password="x",
        full_name="SSRF Admin",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    test_db_session.add(admin)
    await test_db_session.flush()
    test_db_session.add(
        PermissionRule(
            user_id=admin.id,
            resource_type=ResourceType.GLOBAL,
            action=PermissionAction.MANAGE_CONNECTIONS,
            effect=PermissionEffect.ALLOW,
        )
    )
    await test_db_session.flush()

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=admin, role_ids=[], is_superadmin=False, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for bad_host in ["127.0.0.1", "169.254.169.254", "::1", "::ffff:127.0.0.1"]:
                r_create = await client.post(
                    "/api/v1/connections",
                    json={
                        "name": f"ssrf_{suffix}_{bad_host}",
                        "engine_type": "POSTGRESQL",
                        "host": bad_host,
                        "port": 5432,
                        "database_name": "db",
                        "owner": "owner",
                        "credentials": {"username": "u", "password": "p"},
                    },
                )
                assert r_create.status_code == 400, (
                    f"Expected 400 for POST /connections with host={bad_host}, got {r_create.status_code}"
                )

            # Create a valid RFC 1918 connection, then try updating it to 169.254.169.254
            r_ok = await client.post(
                "/api/v1/connections",
                json={
                    "name": f"ok_{suffix}",
                    "engine_type": "POSTGRESQL",
                    "host": "10.0.0.5",
                    "port": 5432,
                    "database_name": "db",
                    "owner": "owner",
                    "credentials": {"username": "u", "password": "p"},
                },
            )
            assert r_ok.status_code == 201, f"Expected 201 for RFC1918 host, got {r_ok.status_code}: {r_ok.text}"
            conn_id = r_ok.json()["id"]

            r_upd = await client.put(
                f"/api/v1/connections/{conn_id}",
                json={"host": "169.254.169.254"},
            )
            assert r_upd.status_code == 400, (
                f"Expected 400 for PUT /connections/{conn_id} with host=169.254.169.254, got {r_upd.status_code}"
            )
    finally:
        app.dependency_overrides.clear()

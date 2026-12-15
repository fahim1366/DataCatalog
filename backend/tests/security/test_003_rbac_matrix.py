from __future__ import annotations

import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext, get_current_user
from backend.src.api.v1.auth import resolve_effective_permissions
from backend.src.core.database import get_db_session
from backend.src.main import app
from backend.src.models.catalog import CatalogRoutine, CatalogTable, DatabaseSchema, TableType
from backend.src.models.connections import DatabaseConnection, DatabaseEngine
from backend.src.models.identity import Group, GroupRole, Role, User, UserGroup, UserRole, UserStatus
from backend.src.models.rbac import PermissionAction, PermissionEffect, PermissionRule, ResourceType


@pytest.mark.asyncio
async def test_resolve_effective_permissions_no_hardcoded_roles_and_respects_group_deny(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"rbac_u_{suffix}",
        email=f"rbac_u_{suffix}@example.com",
        hashed_password="not-used-here",
        full_name="RBAC Test User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    # Role named ADMIN_CUSTOM with ZERO PermissionRules should NOT grant MANAGE_ROLES
    admin_named_role = Role(
        id=uuid.uuid4(),
        name=f"ADMIN_CUSTOM_{suffix}",
        description="Custom role with ADMIN in name but no rules",
    )
    # Group with a role granting VIEW_AUDIT_LOGS, plus a direct group DENY on VIEW_AUDIT_LOGS
    grp = Group(id=uuid.uuid4(), name=f"grp_{suffix}", is_active=True)
    auditor_role = Role(id=uuid.uuid4(), name=f"AUDITOR_{suffix}")

    test_db_session.add_all([user, admin_named_role, grp, auditor_role])
    await test_db_session.flush()

    test_db_session.add_all(
        [
            UserRole(user_id=user.id, role_id=admin_named_role.id),
            UserGroup(user_id=user.id, group_id=grp.id),
            GroupRole(group_id=grp.id, role_id=auditor_role.id),
            PermissionRule(
                role_id=auditor_role.id,
                resource_type=ResourceType.GLOBAL,
                action=PermissionAction.VIEW_AUDIT_LOGS,
                effect=PermissionEffect.ALLOW,
            ),
            PermissionRule(
                group_id=grp.id,
                resource_type=ResourceType.GLOBAL,
                action=PermissionAction.VIEW_AUDIT_LOGS,
                effect=PermissionEffect.DENY,
            ),
            PermissionRule(
                group_id=grp.id,
                resource_type=ResourceType.GLOBAL,
                action=PermissionAction.EXPORT_REPORTS,
                effect=PermissionEffect.ALLOW,
            ),
        ]
    )
    await test_db_session.flush()

    perms = await resolve_effective_permissions(
        test_db_session, user, [admin_named_role.id], [admin_named_role.name]
    )

    # Hardcoded "ADMIN" role name must NOT grant MANAGE_ROLES
    assert PermissionAction.MANAGE_ROLES.value not in perms
    # Group ALLOW must be granted
    assert PermissionAction.EXPORT_REPORTS.value in perms
    # Group DENY must override GroupRole ALLOW
    assert PermissionAction.VIEW_AUDIT_LOGS.value not in perms


@pytest.mark.asyncio
async def test_permissions_and_roles_endpoints_require_manage_roles(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    unpriv_user = User(
        id=uuid.uuid4(),
        username=f"unpriv_{suffix}",
        email=f"unpriv_{suffix}@example.com",
        hashed_password="x",
        full_name="Unprivileged",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    test_db_session.add(unpriv_user)
    await test_db_session.flush()

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=unpriv_user, role_ids=[], is_superadmin=False, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.get("/api/v1/permissions")
            assert r1.status_code == 403, f"Expected 403 for GET /permissions, got {r1.status_code}"
            r2 = await client.get("/api/v1/roles")
            assert r2.status_code == 403, f"Expected 403 for GET /roles, got {r2.status_code}"
            r3 = await client.get("/api/v1/roles/permissions-registry")
            assert r3.status_code == 403, f"Expected 403 for GET /roles/permissions-registry, got {r3.status_code}"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_users_and_groups_rbac_and_superadmin_escalation_guard(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    unpriv_user = User(
        id=uuid.uuid4(),
        username=f"unpriv_ug_{suffix}",
        email=f"unpriv_ug_{suffix}@example.com",
        hashed_password="x",
        full_name="Unpriv UG",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    user_admin = User(
        id=uuid.uuid4(),
        username=f"uadmin_{suffix}",
        email=f"uadmin_{suffix}@example.com",
        hashed_password="x",
        full_name="User Admin",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    test_db_session.add_all([unpriv_user, user_admin])
    await test_db_session.flush()
    test_db_session.add(
        PermissionRule(
            user_id=user_admin.id,
            resource_type=ResourceType.GLOBAL,
            action=PermissionAction.MANAGE_USERS,
            effect=PermissionEffect.ALLOW,
        )
    )
    await test_db_session.flush()

    current = {"user": unpriv_user}

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=current["user"], role_ids=[], is_superadmin=False, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Unprivileged user must get 403 on GET /users
            r_list = await client.get("/api/v1/users")
            assert r_list.status_code == 403, f"Expected 403 for GET /users, got {r_list.status_code}"

            # 2. Custom-role admin with MANAGE_USERS must be allowed to POST /groups (not blocked by is_superadmin-only)
            current["user"] = user_admin
            r_grp = await client.post("/api/v1/groups", json={"name": f"grp_new_{suffix}", "description": "test"})
            assert r_grp.status_code == 201, f"Expected 201 for POST /groups, got {r_grp.status_code}: {r_grp.text}"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_audit_logs_group_deny_and_tags_user_allow(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"at_{suffix}",
        email=f"at_{suffix}@example.com",
        hashed_password="x",
        full_name="Audit Tags User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    role = Role(id=uuid.uuid4(), name=f"AT_ROLE_{suffix}")
    grp = Group(id=uuid.uuid4(), name=f"AT_GRP_{suffix}", is_active=True)
    test_db_session.add_all([user, role, grp])
    await test_db_session.flush()

    test_db_session.add_all(
        [
            UserRole(user_id=user.id, role_id=role.id),
            UserGroup(user_id=user.id, group_id=grp.id),
            PermissionRule(
                role_id=role.id,
                resource_type=ResourceType.GLOBAL,
                action=PermissionAction.VIEW_AUDIT_LOGS,
                effect=PermissionEffect.ALLOW,
            ),
            PermissionRule(
                group_id=grp.id,
                resource_type=ResourceType.GLOBAL,
                action=PermissionAction.VIEW_AUDIT_LOGS,
                effect=PermissionEffect.DENY,
            ),
            PermissionRule(
                user_id=user.id,
                resource_type=ResourceType.GLOBAL,
                action=PermissionAction.MANAGE_TAGS,
                effect=PermissionEffect.ALLOW,
            ),
        ]
    )
    await test_db_session.flush()

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=user, role_ids=[role.id], is_superadmin=False, group_ids=[grp.id])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_audit = await client.get("/api/v1/audit-logs")
            assert r_audit.status_code == 403, f"Expected 403 due to group DENY, got {r_audit.status_code}"

            r_tag = await client.post("/api/v1/tags", json={"name": f"Tag_{suffix}", "color": "#3B82F6"})
            assert r_tag.status_code == 201, f"Expected 201 for user ALLOW MANAGE_TAGS, got {r_tag.status_code}: {r_tag.text}"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_ingestion_bulk_requires_manage_connections(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    unpriv = User(
        id=uuid.uuid4(),
        username=f"ing_unpriv_{suffix}",
        email=f"ing_unpriv_{suffix}@example.com",
        hashed_password="x",
        full_name="Unpriv Ingest",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    test_db_session.add(unpriv)
    await test_db_session.flush()

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=unpriv, role_ids=[], is_superadmin=False, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r = await client.post(
                "/api/v1/ingestion/bulk",
                json={
                    "connection_id": str(uuid.uuid4()),
                    "schema_name": "public",
                    "tables": [],
                },
            )
            assert r.status_code == 403, f"Expected 403 for POST /ingestion/bulk without MANAGE_CONNECTIONS, got {r.status_code}"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_table_subresources_enforce_table_rbac_deny(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"subres_{suffix}",
        email=f"subres_{suffix}@example.com",
        hashed_password="x",
        full_name="Subres User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"conn_sub_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.5",
        port=5432,
        database_name=f"db_{suffix}",
        owner="owner",
        kek_version=1,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        custom_params={},
    )
    schema = DatabaseSchema(
        id=uuid.uuid4(),
        connection_id=conn.id,
        name=f"sch_{suffix}",
    )
    table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"tbl_{suffix}",
        table_type=TableType.TABLE,
    )
    test_db_session.add_all([user, conn, schema, table])
    await test_db_session.flush()

    test_db_session.add_all(
        [
            PermissionRule(
                user_id=user.id,
                resource_type=ResourceType.GLOBAL,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.ALLOW,
            ),
            PermissionRule(
                user_id=user.id,
                resource_type=ResourceType.TABLE,
                resource_id=table.id,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.DENY,
            ),
        ]
    )
    await test_db_session.flush()

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=user, role_ids=[], is_superadmin=False, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            for url in [
                f"/api/v1/tables/{table.id}/versions",
                f"/api/v1/tables/{table.id}/versions/compare?v1=1&v2=2",
                f"/api/v1/tables/{table.id}/statistics",
                f"/api/v1/tables/{table.id}/drift",
                f"/api/v1/tables/{table.id}/change-logs",
            ]:
                resp = await client.get(url)
                assert resp.status_code in (403, 404), f"Expected 403/404 for denied table on {url}, got {resp.status_code}"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_catalog_objects_filters_denied_routines(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"routine_u_{suffix}",
        email=f"routine_u_{suffix}@example.com",
        hashed_password="x",
        full_name="Routine User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"conn_r_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.5",
        port=5432,
        database_name=f"db_r_{suffix}",
        owner="owner",
        kek_version=1,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        custom_params={},
    )
    allowed_schema = DatabaseSchema(id=uuid.uuid4(), connection_id=conn.id, name=f"sch_ok_{suffix}")
    denied_schema = DatabaseSchema(id=uuid.uuid4(), connection_id=conn.id, name=f"sch_no_{suffix}")
    test_db_session.add_all([user, conn, allowed_schema, denied_schema])
    await test_db_session.flush()

    ok_fn = CatalogRoutine(
        id=uuid.uuid4(),
        schema_id=allowed_schema.id,
        name=f"fn_ok_{suffix}",
        routine_type="FUNCTION",
        language="sql",
    )
    denied_fn = CatalogRoutine(
        id=uuid.uuid4(),
        schema_id=denied_schema.id,
        name=f"fn_denied_{suffix}",
        routine_type="FUNCTION",
        language="sql",
    )
    test_db_session.add_all([ok_fn, denied_fn])
    await test_db_session.flush()

    test_db_session.add_all(
        [
            PermissionRule(
                user_id=user.id,
                resource_type=ResourceType.GLOBAL,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.ALLOW,
            ),
            PermissionRule(
                user_id=user.id,
                resource_type=ResourceType.SCHEMA,
                resource_id=denied_schema.id,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.DENY,
            ),
        ]
    )
    await test_db_session.flush()

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=user, role_ids=[], is_superadmin=False, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/v1/catalog/objects")
            assert resp.status_code == 200
            data = resp.json()
            fn_names = [item["name"] for item in data.get("functions", [])]
            assert f"fn_ok_{suffix}" in fn_names
            assert f"fn_denied_{suffix}" not in fn_names
    finally:
        app.dependency_overrides.clear()

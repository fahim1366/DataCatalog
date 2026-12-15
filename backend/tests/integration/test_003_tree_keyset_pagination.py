from __future__ import annotations

import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext, get_current_user
from backend.src.core.database import get_db_session
from backend.src.main import app
from backend.src.models.catalog import CatalogTable, DatabaseSchema, TableType
from backend.src.models.connections import DatabaseConnection, DatabaseEngine
from backend.src.models.identity import User, UserStatus
from backend.src.models.rbac import (
    Category,
    CategoryAssignment,
    EntityType,
    PermissionAction,
    PermissionEffect,
    PermissionRule,
    ResourceType,
)


@pytest.mark.asyncio
async def test_physical_tree_keyset_pagination_and_rbac(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"tree_p_{suffix}",
        email=f"tree_p_{suffix}@example.com",
        hashed_password="x",
        full_name="Tree User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    conns = [
        DatabaseConnection(
            id=uuid.uuid4(),
            name=f"conn_{i}_{suffix}",
            engine_type=DatabaseEngine.POSTGRESQL,
            host="10.0.0.5",
            port=5432,
            database_name=f"db_{i}_{suffix}",
            owner="owner",
            kek_version=1,
            encrypted_dek=b"dek",
            encrypted_credentials=b"creds",
            custom_params={},
        )
        for i in range(3)
    ]
    test_db_session.add_all([user, *conns])
    await test_db_session.flush()

    schemas = [
        DatabaseSchema(id=uuid.uuid4(), connection_id=c.id, name=f"sch_{i}_{suffix}")
        for i, c in enumerate(conns)
    ]
    test_db_session.add_all(schemas)
    await test_db_session.flush()

    t1 = CatalogTable(id=uuid.uuid4(), schema_id=schemas[0].id, name=f"t_a_{suffix}", table_type=TableType.TABLE)
    t2 = CatalogTable(id=uuid.uuid4(), schema_id=schemas[0].id, name=f"t_b_{suffix}", table_type=TableType.TABLE)
    t3 = CatalogTable(id=uuid.uuid4(), schema_id=schemas[0].id, name=f"t_c_{suffix}", table_type=TableType.TABLE)
    t_denied = CatalogTable(id=uuid.uuid4(), schema_id=schemas[0].id, name=f"t_denied_{suffix}", table_type=TableType.TABLE)
    t_s1 = CatalogTable(id=uuid.uuid4(), schema_id=schemas[1].id, name=f"t_s1_{suffix}", table_type=TableType.TABLE)
    t_s2 = CatalogTable(id=uuid.uuid4(), schema_id=schemas[2].id, name=f"t_s2_{suffix}", table_type=TableType.TABLE)
    test_db_session.add_all([t1, t2, t3, t_denied, t_s1, t_s2])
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
                resource_id=t_denied.id,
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
            r_root = await client.get(f"/api/v1/tables/tree/physical?limit=2&search={suffix}")
            assert r_root.status_code == 200
            body = r_root.json()
            assert isinstance(body, dict), f"Expected paginated dict, got {type(body)}"
            assert len(body["items"]) == 2
            assert body["has_more"] is True
            assert body["next_cursor"] is not None

            r_tbl1 = await client.get(
                f"/api/v1/tables/tree/physical?node_type=table&parent_id={schemas[0].id}&limit=2"
            )
            assert r_tbl1.status_code == 200
            b1 = r_tbl1.json()
            assert len(b1["items"]) == 2
            assert b1["has_more"] is True

            r_tbl2 = await client.get(
                f"/api/v1/tables/tree/physical?node_type=table&parent_id={schemas[0].id}&limit=2&cursor={b1['next_cursor']}"
            )
            assert r_tbl2.status_code == 200
            b2 = r_tbl2.json()
            all_names = [it["name"] for it in b1["items"]] + [it["name"] for it in b2["items"]]
            assert f"t_denied_{suffix}" not in all_names
            assert set(all_names) == {f"t_a_{suffix}", f"t_b_{suffix}", f"t_c_{suffix}"}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_category_tree_keyset_pagination_active_only_and_rbac(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"tree_c_{suffix}",
        email=f"tree_c_{suffix}@example.com",
        hashed_password="x",
        full_name="Cat Tree User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    cats = [
        Category(id=uuid.uuid4(), name=f"cat_{i}_{suffix}", status="ACTIVE")
        for i in range(3)
    ]
    archived_cat = Category(id=uuid.uuid4(), name=f"cat_arch_{suffix}", status="ARCHIVED")
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"conn_c_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.5",
        port=5432,
        database_name=f"db_c_{suffix}",
        owner="owner",
        kek_version=1,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        custom_params={},
    )
    schema = DatabaseSchema(id=uuid.uuid4(), connection_id=conn.id, name=f"sch_c_{suffix}")
    t_ok1 = CatalogTable(id=uuid.uuid4(), schema_id=schema.id, name=f"ct_a_{suffix}", table_type=TableType.TABLE)
    t_ok2 = CatalogTable(id=uuid.uuid4(), schema_id=schema.id, name=f"ct_b_{suffix}", table_type=TableType.TABLE)
    t_deny = CatalogTable(id=uuid.uuid4(), schema_id=schema.id, name=f"ct_deny_{suffix}", table_type=TableType.TABLE)
    test_db_session.add_all([user, *cats, archived_cat, conn, schema, t_ok1, t_ok2, t_deny])
    await test_db_session.flush()

    test_db_session.add_all(
        [
            CategoryAssignment(category_id=cats[0].id, entity_type=EntityType.TABLE, entity_id=t_ok1.id),
            CategoryAssignment(category_id=cats[0].id, entity_type=EntityType.TABLE, entity_id=t_ok2.id),
            CategoryAssignment(category_id=cats[0].id, entity_type=EntityType.TABLE, entity_id=t_deny.id),
            PermissionRule(
                user_id=user.id,
                resource_type=ResourceType.GLOBAL,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.ALLOW,
            ),
            PermissionRule(
                user_id=user.id,
                resource_type=ResourceType.TABLE,
                resource_id=t_deny.id,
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
            r1 = await client.get("/api/v1/categories/tree?limit=2")
            assert r1.status_code == 200
            b1 = r1.json()
            assert isinstance(b1, dict), f"Expected paginated dict, got {type(b1)}"
            assert len(b1["items"]) == 2
            assert all(it["metadata"].get("status") == "ACTIVE" for it in b1["items"])

            r_items = await client.get(
                f"/api/v1/categories/tree?node_type=items&parent_id={cats[0].id}&limit=10"
            )
            assert r_items.status_code == 200
            bi = r_items.json()
            names = [it["name"] for it in bi["items"]]
            assert f"ct_deny_{suffix}" not in names
            assert set(names) == {f"ct_a_{suffix}", f"ct_b_{suffix}"}
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_category_tree_includes_assigned_databases(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"tree_db_{suffix}",
        email=f"tree_db_{suffix}@example.com",
        hashed_password="x",
        full_name="Cat DB Tree User",
        is_superadmin=True,
        status=UserStatus.ACTIVE,
    )
    cat = Category(id=uuid.uuid4(), name=f"cat_db_{suffix}", status="ACTIVE")
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"assigned_pg_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.8",
        port=5432,
        database_name=f"analytics_{suffix}",
        owner="owner",
        kek_version=1,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        custom_params={},
    )
    test_db_session.add_all([user, cat, conn])
    await test_db_session.flush()

    test_db_session.add(
        CategoryAssignment(category_id=cat.id, entity_type=EntityType.DATABASE, entity_id=conn.id)
    )
    await test_db_session.flush()

    async def _override_db():
        yield test_db_session

    async def _override_user():
        return UserContext(user=user, role_ids=[], is_superadmin=True, group_ids=[])

    app.dependency_overrides[get_db_session] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_root = await client.get("/api/v1/categories/tree?limit=100")
            assert r_root.status_code == 200
            root_items = r_root.json()["items"]
            cat_node = next((it for it in root_items if it["id"] == str(cat.id)), None)
            assert cat_node is not None
            assert cat_node["has_children"] is True
            assert cat_node["metadata"]["assigned_databases_count"] == 1

            r_items = await client.get(
                f"/api/v1/categories/tree?node_type=items&parent_id={cat.id}&limit=50"
            )
            assert r_items.status_code == 200
            items = r_items.json()["items"]
            assert len(items) == 1
            assert items[0]["node_type"] == "database"
            assert items[0]["name"] == f"assigned_pg_{suffix}"
            assert items[0]["metadata"]["engine_type"] == "POSTGRESQL"
            assert items[0]["metadata"]["database_name"] == f"analytics_{suffix}"
    finally:
        app.dependency_overrides.clear()

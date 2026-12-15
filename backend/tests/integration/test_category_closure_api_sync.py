from __future__ import annotations

import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext, build_table_rbac_filter
from backend.src.core.database import get_db_session
from backend.src.main import app
from backend.src.models.catalog import CatalogTable, DatabaseSchema, TableType
from backend.src.models.connections import DatabaseConnection, DatabaseEngine
from backend.src.models.identity import Role, User, UserRole, UserStatus
from backend.src.models.rbac import (
    CategoryAssignment,
    CategoryClosure,
    EntityType,
    PermissionAction,
    PermissionEffect,
    PermissionRule,
    ResourceType,
)
from backend.src.services.auth.jwt_service import auth_service


@pytest.mark.asyncio
async def test_api_created_child_category_inherits_parent_rbac_via_closure(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]

    admin = User(
        id=uuid.uuid4(),
        username=f"cat_admin_{suffix}",
        email=f"cat_admin_{suffix}@example.com",
        hashed_password=auth_service.hash_password("Pass1234#"),
        full_name="Cat Admin",
        status=UserStatus.ACTIVE,
        is_superadmin=True,
    )
    viewer_role = Role(
        id=uuid.uuid4(),
        name=f"CatViewerRole_{suffix}",
        description="Viewer role",
        is_system_role=False,
    )
    viewer = User(
        id=uuid.uuid4(),
        username=f"cat_viewer_{suffix}",
        email=f"cat_viewer_{suffix}@example.com",
        hashed_password=auth_service.hash_password("Pass1234#"),
        full_name="Cat Viewer",
        status=UserStatus.ACTIVE,
        is_superadmin=False,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"conn_cat_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="127.0.0.1",
        port=5432,
        database_name=f"db_cat_{suffix}",
        owner=admin.username,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        is_active=True,
    )
    schema = DatabaseSchema(id=uuid.uuid4(), connection_id=conn.id, name=f"sch_{suffix}")
    table = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"tbl_cat_{suffix}",
        table_type=TableType.TABLE,
    )
    test_db_session.add_all([admin, viewer_role, viewer, conn, schema, table])
    await test_db_session.flush()
    test_db_session.add(UserRole(user_id=viewer.id, role_id=viewer_role.id))
    await test_db_session.flush()

    admin_token = auth_service.create_access_token(
        data={
            "sub": str(admin.id),
            "username": admin.username,
            "email": admin.email,
            "roles": ["Superadmin"],
            "is_superadmin": True,
        }
    )

    async def override_db():
        yield test_db_session

    app.dependency_overrides[get_db_session] = override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            headers = {"Authorization": f"Bearer {admin_token}"}

            # 1. Create parent category via API
            parent_resp = await client.post(
                "/api/v1/categories",
                json={"name": f"Parent_{suffix}", "status": "ACTIVE"},
                headers=headers,
            )
            assert parent_resp.status_code == 201
            parent_id = uuid.UUID(parent_resp.json()["id"])

            # 2. Grant VIEW_METADATA ALLOW on parent category to viewer_role
            test_db_session.add(
                PermissionRule(
                    id=uuid.uuid4(),
                    role_id=viewer_role.id,
                    resource_type=ResourceType.CATEGORY,
                    resource_id=parent_id,
                    action=PermissionAction.VIEW_METADATA,
                    effect=PermissionEffect.ALLOW,
                )
            )
            await test_db_session.flush()

            # 3. Create child category under parent via API
            child_resp = await client.post(
                "/api/v1/categories",
                json={"name": f"Child_{suffix}", "parent_id": str(parent_id), "status": "ACTIVE"},
                headers=headers,
            )
            assert child_resp.status_code == 201
            child_id = uuid.UUID(child_resp.json()["id"])

            # 4. Assign table to child category
            test_db_session.add(
                CategoryAssignment(
                    id=uuid.uuid4(),
                    category_id=child_id,
                    entity_type=EntityType.TABLE,
                    entity_id=table.id,
                )
            )
            await test_db_session.flush()

            # 5. Verify child category inherits parent RBAC via build_table_rbac_filter
            viewer_ctx = UserContext(user=viewer, role_ids=[viewer_role.id], is_superadmin=False)
            rbac_filter = build_table_rbac_filter(viewer_ctx, PermissionAction.VIEW_METADATA)
            visible_ids = set(
                (await test_db_session.execute(rbac_filter(select(CatalogTable.id)))).scalars().all()
            )
            assert table.id in visible_ids, "Child category created via API must inherit parent RBAC via category_closure"

            # 6. Create second root and reparent child under it; verify cycle detection
            root2_resp = await client.post(
                "/api/v1/categories",
                json={"name": f"Root2_{suffix}", "status": "ACTIVE"},
                headers=headers,
            )
            assert root2_resp.status_code == 201
            root2_id = uuid.UUID(root2_resp.json()["id"])

            # Cycle: trying to set parent's parent_id to child_id must fail with 400
            cycle_resp = await client.put(
                f"/api/v1/categories/{parent_id}",
                json={"name": f"Parent_{suffix}", "parent_id": str(child_id), "status": "ACTIVE"},
                headers=headers,
            )
            assert cycle_resp.status_code == 400

            # Reparent child under root2 -> table should no longer be visible via parent_id RBAC
            reparent_resp = await client.put(
                f"/api/v1/categories/{child_id}",
                json={"name": f"Child_{suffix}", "parent_id": str(root2_id), "status": "ACTIVE"},
                headers=headers,
            )
            assert reparent_resp.status_code == 200
            visible_after_reparent = set(
                (await test_db_session.execute(rbac_filter(select(CatalogTable.id)))).scalars().all()
            )
            assert table.id not in visible_after_reparent

            # 7. Delete root2? No, delete a leaf category and verify closure rows are removed
            leaf_resp = await client.post(
                "/api/v1/categories",
                json={"name": f"Leaf_{suffix}", "parent_id": str(root2_id), "status": "ACTIVE"},
                headers=headers,
            )
            assert leaf_resp.status_code == 201
            leaf_id = uuid.UUID(leaf_resp.json()["id"])

            del_resp = await client.delete(f"/api/v1/categories/{leaf_id}", headers=headers)
            assert del_resp.status_code == 204
            rem_closure = (
                await test_db_session.execute(
                    select(CategoryClosure).where(
                        (CategoryClosure.ancestor_id == leaf_id) | (CategoryClosure.descendant_id == leaf_id)
                    )
                )
            ).scalars().all()
            assert rem_closure == []
    finally:
        app.dependency_overrides.pop(get_db_session, None)

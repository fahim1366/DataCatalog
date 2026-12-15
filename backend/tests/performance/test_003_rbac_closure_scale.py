from __future__ import annotations

import statistics
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext, build_table_rbac_filter
from backend.src.models.catalog import CatalogTable, DatabaseSchema, LifecycleStatus, TableType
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


@pytest.mark.asyncio
async def test_build_table_rbac_filter_uses_closure_and_meets_160k_scale_p95(
    test_db_session: AsyncSession,
) -> None:
    rbac_src = (
        Path(__file__).resolve().parents[2] / "src" / "api" / "dependencies" / "rbac.py"
    ).read_text(encoding="utf-8")
    assert "WITH RECURSIVE" not in rbac_src, "build_table_rbac_filter must not use correlated WITH RECURSIVE CTEs"

    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"scale_u_{suffix}",
        email=f"scale_u_{suffix}@example.com",
        hashed_password="x",
        full_name="Scale User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"scale_conn_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.5",
        port=5432,
        database_name=f"scale_db_{suffix}",
        owner="owner",
        kek_version=1,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        custom_params={},
    )
    schema = DatabaseSchema(id=uuid.uuid4(), connection_id=conn.id, name=f"scale_sch_{suffix}")
    root_cat = Category(id=uuid.uuid4(), name=f"root_cat_{suffix}", status="ACTIVE")
    leaf_cat = Category(id=uuid.uuid4(), name=f"leaf_cat_{suffix}", parent_id=root_cat.id, status="ACTIVE")
    test_db_session.add_all([user, conn, schema, root_cat, leaf_cat])
    await test_db_session.flush()
    await test_db_session.execute(text("ANALYZE catalog_tables;"))
    await test_db_session.execute(text("ANALYZE category_assignments;"))
    await test_db_session.execute(text("ANALYZE category_closure;"))

    test_db_session.add_all(
        [
            CategoryClosure(ancestor_id=root_cat.id, descendant_id=root_cat.id, depth=0),
            CategoryClosure(ancestor_id=leaf_cat.id, descendant_id=leaf_cat.id, depth=0),
            CategoryClosure(ancestor_id=root_cat.id, descendant_id=leaf_cat.id, depth=1),
            PermissionRule(
                user_id=user.id,
                resource_type=ResourceType.CATEGORY,
                resource_id=root_cat.id,
                action=PermissionAction.VIEW_METADATA,
                effect=PermissionEffect.ALLOW,
            ),
        ]
    )
    await test_db_session.flush()
    await test_db_session.execute(text("ANALYZE catalog_tables;"))
    await test_db_session.execute(text("ANALYZE category_assignments;"))
    await test_db_session.execute(text("ANALYZE category_closure;"))

    # Seed 160,000 tables efficiently via generate_series
    await test_db_session.execute(
        text(
            """
            INSERT INTO catalog_tables (id, schema_id, name, table_type, status)
            SELECT uuid_generate_v4(), :sid, 'scale_tbl_' || g, 'TABLE', 'ACTIVE'
            FROM generate_series(1, 160000) AS g
            """
        ),
        {"sid": schema.id},
    )

    # Assign 200 tables to leaf_cat
    await test_db_session.execute(
        text(
            """
            INSERT INTO category_assignments (id, category_id, entity_type, entity_id)
            SELECT uuid_generate_v4(), :cid, 'TABLE', id
            FROM catalog_tables
            WHERE schema_id = :sid
            LIMIT 200
            """
        ),
        {"cid": leaf_cat.id, "sid": schema.id},
    )
    await test_db_session.flush()
    await test_db_session.execute(text("ANALYZE catalog_tables;"))
    await test_db_session.execute(text("ANALYZE category_assignments;"))
    await test_db_session.execute(text("ANALYZE category_closure;"))

    user_ctx = UserContext(user=user, role_ids=[], is_superadmin=False, group_ids=[])
    rbac_filter = build_table_rbac_filter(user_ctx, PermissionAction.VIEW_METADATA)
    stmt = rbac_filter(
        select(CatalogTable.id, CatalogTable.name)
        .where(
            CatalogTable.schema_id == schema.id,
            CatalogTable.status != LifecycleStatus.DELETED,
        )
        .order_by(CatalogTable.name.asc(), CatalogTable.id.asc())
        .limit(50)
    )

    latencies_ms: list[float] = []
    for _ in range(20):
        t0 = time.perf_counter()
        rows = (await test_db_session.execute(stmt)).all()
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        assert len(rows) == 50

    latencies_ms.sort()
    p95 = latencies_ms[int(0.95 * len(latencies_ms)) - 1]
    assert p95 < 100.0, f"Expected p95 < 100ms at 160k tables, got {p95:.2f}ms (samples={latencies_ms})"

from __future__ import annotations

import uuid
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext
from backend.src.models.catalog import CatalogTable, DatabaseSchema, TableType
from backend.src.models.connections import DatabaseConnection, DatabaseEngine
from backend.src.models.identity import User, UserStatus
from backend.src.models.rbac import (
    CategoryClosure,
    PermissionAction,
    PermissionEffect,
    PermissionRule,
    ResourceType,
)
from backend.src.services.catalog.search_service import search_service
from backend.src.services.rbac.category_service import CategoryService


@pytest.mark.asyncio
async def test_category_closure_create_reparent_cycle_and_delete(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]

    root1 = await CategoryService.create_category(test_db_session, name=f"root1_{suffix}")
    root2 = await CategoryService.create_category(test_db_session, name=f"root2_{suffix}")
    child = await CategoryService.create_category(test_db_session, name=f"child_{suffix}", parent_id=root1.id)
    grand = await CategoryService.create_category(test_db_session, name=f"grand_{suffix}", parent_id=child.id)

    # Verify closure rows for root1 -> child -> grand
    rows = (
        await test_db_session.execute(
            select(CategoryClosure).where(CategoryClosure.descendant_id == grand.id)
        )
    ).scalars().all()
    depth_by_anc = {r.ancestor_id: r.depth for r in rows}
    assert depth_by_anc == {grand.id: 0, child.id: 1, root1.id: 2}

    # Cycle rejection: reparenting root1 under grand must raise ValueError
    with pytest.raises(ValueError):
        await CategoryService.reparent_category(test_db_session, root1.id, grand.id)

    # Reparent child under root2
    await CategoryService.reparent_category(test_db_session, child.id, root2.id)
    rows_after = (
        await test_db_session.execute(
            select(CategoryClosure).where(CategoryClosure.descendant_id == grand.id)
        )
    ).scalars().all()
    depth_after = {r.ancestor_id: r.depth for r in rows_after}
    assert depth_after == {grand.id: 0, child.id: 1, root2.id: 2}

    # Delete child -> closure rows for child removed
    await CategoryService.delete_category(test_db_session, child.id)
    rem = (
        await test_db_session.execute(
            select(CategoryClosure).where(CategoryClosure.ancestor_id == child.id)
        )
    ).scalars().all()
    assert rem == []


@pytest.mark.asyncio
async def test_effective_description_approved_first_and_bilingual_persian_search(
    test_db_session: AsyncSession,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = User(
        id=uuid.uuid4(),
        username=f"srch_u_{suffix}",
        email=f"srch_u_{suffix}@example.com",
        hashed_password="x",
        full_name="Search User",
        is_superadmin=False,
        status=UserStatus.ACTIVE,
    )
    conn = DatabaseConnection(
        id=uuid.uuid4(),
        name=f"conn_srch_{suffix}",
        engine_type=DatabaseEngine.POSTGRESQL,
        host="10.0.0.5",
        port=5432,
        database_name=f"db_srch_{suffix}",
        owner="owner",
        kek_version=1,
        encrypted_dek=b"dek",
        encrypted_credentials=b"creds",
        custom_params={},
    )
    schema = DatabaseSchema(id=uuid.uuid4(), connection_id=conn.id, name=f"sch_srch_{suffix}")
    tbl = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"tbl_srch_{suffix}",
        table_type=TableType.TABLE,
        source_description="Source Desc",
        approved_description="گزارش مشتریان بانک",
        ai_suggested_description="AI Desc",
    )
    tbl_ai = CatalogTable(
        id=uuid.uuid4(),
        schema_id=schema.id,
        name=f"tbl_ai_{suffix}",
        table_type=TableType.TABLE,
        source_description=None,
        approved_description=None,
        ai_suggested_description="AI Only Desc",
    )
    test_db_session.add_all([user, conn, schema, tbl, tbl_ai])
    await test_db_session.flush()
    test_db_session.add(
        PermissionRule(
            user_id=user.id,
            resource_type=ResourceType.GLOBAL,
            action=PermissionAction.VIEW_METADATA,
            effect=PermissionEffect.ALLOW,
        )
    )
    await test_db_session.flush()
    await test_db_session.refresh(tbl)
    await test_db_session.refresh(tbl_ai)

    # 1. APPROVED_FIRST precedence
    assert tbl.effective_description == "گزارش مشتریان بانک"
    assert tbl_ai.effective_description == "AI Only Desc"

    # 2. Persian Arabic-ye/kaf + ZWNJ normalization in search
    user_ctx = UserContext(user=user, role_ids=[], is_superadmin=False, group_ids=[])
    res = await search_service.search(
        session=test_db_session,
        user_ctx=user_ctx,
        query="مشتريان\u200c بانك",
        limit=20,
    )
    found_ids = {str(item["id"]) for item in res[0]}
    assert str(tbl.id) in found_ids, "Normalized Persian query failed to match ی/ک row"

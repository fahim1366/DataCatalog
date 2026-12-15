from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
import uuid
from pydantic import BaseModel, ConfigDict, Field
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, exists, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import (
    UserContext,
    build_table_rbac_filter,
    get_current_user,
    require_permission,
    user_rule_matches,
)
from backend.src.api.v1.tables import (
    PaginatedTreeResponse,
    TreeNodeItem,
    _decode_tree_cursor,
    _encode_tree_cursor,
)
from backend.src.core.database import get_db_session
from backend.src.models.catalog import CatalogColumn, CatalogTable, LifecycleStatus, DatabaseSchema
from backend.src.models.connections import DatabaseConnection
from backend.src.models.rbac import (
    Category,
    CategoryAssignment,
    CategoryClosure,
    EntityType,
    PermissionAction,
    PermissionEffect,
    PermissionRule,
)
from backend.src.services.audit.audit_service import record_audit_event
from backend.src.services.rbac.category_service import CategoryService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/categories", tags=["Categories"])


class CategoryCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None
    parent_id: Optional[uuid.UUID] = None
    status: Optional[str] = Field(default="ACTIVE", pattern="^(ACTIVE|INACTIVE)$")


class CategoryUpdateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None
    parent_id: Optional[uuid.UUID] = None
    status: Optional[str] = Field(default="ACTIVE", pattern="^(ACTIVE|INACTIVE)$")


class CategoryResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: Optional[str] = None
    parent_id: Optional[uuid.UUID] = None
    status: str = "ACTIVE"
    assigned_tables_count: int = 0

    model_config = ConfigDict(from_attributes=True)


class CategoryTreeNode(BaseModel):
    id: uuid.UUID
    name: str
    description: Optional[str] = None
    parent_id: Optional[uuid.UUID] = None
    status: str = "ACTIVE"
    assigned_tables_count: int = 0
    assigned_databases_count: int = 0
    children_count: int = 0
    tables: List[Dict[str, Any]] = Field(default_factory=list)
    databases: List[Dict[str, Any]] = Field(default_factory=list)
    children: List[CategoryTreeNode] = Field(default_factory=list)


class CategoryAssignmentRequest(BaseModel):
    category_id: uuid.UUID
    entity_type: str = Field(default="TABLE", pattern="^(TABLE|COLUMN|DATABASE|SCHEMA)$")
    entity_id: uuid.UUID


class CategoryAssignmentItem(BaseModel):
    id: uuid.UUID
    category_id: uuid.UUID
    category_name: Optional[str] = None
    entity_type: str
    entity_id: uuid.UUID
    table_name: Optional[str] = None
    schema_name: Optional[str] = None
    database_name: Optional[str] = None
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


class AvailableTableItem(BaseModel):
    id: uuid.UUID
    name: str
    schema_name: str
    database_name: str
    row_count_estimate: Optional[int] = None

    model_config = ConfigDict(from_attributes=True)


@router.get("", response_model=List[CategoryResponse], summary="List all business categories")
async def list_categories(
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> List[CategoryResponse]:
    """Lists all business categories with table assignment counts."""
    stmt = (
        select(
            Category,
            func.count(CategoryAssignment.id).label("table_count"),
        )
        .outerjoin(
            CategoryAssignment,
            (CategoryAssignment.category_id == Category.id)
            & (CategoryAssignment.entity_type == EntityType.TABLE),
        )
        .group_by(Category.id)
        .order_by(Category.name.asc())
    )
    result = await db.execute(stmt)
    rows = result.all()

    return [
        CategoryResponse(
            id=cat.id,
            name=cat.name,
            description=cat.description,
            parent_id=cat.parent_id,
            status=cat.status if hasattr(cat, "status") and cat.status else "ACTIVE",
            assigned_tables_count=count_val,
        )
        for cat, count_val in rows
    ]


@router.get("/tree", response_model=PaginatedTreeResponse, summary="Keyset-paginated Category Tree")
async def get_category_tree(
    parent_id: Optional[uuid.UUID] = Query(None, description="Parent category ID (omit for root categories)"),
    node_type: Literal["category", "items"] = Query("category", description="Fetch child categories or assigned items"),
    cursor: Optional[str] = Query(None, description="Opaque base64url keyset cursor"),
    limit: int = Query(50, ge=1, le=200, description="Maximum items per page (1..200)"),
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> PaginatedTreeResponse:
    """
    Returns one hierarchy level of the Business Category Tree (ACTIVE categories or
    RBAC-filtered assigned items) using deterministic keyset pagination (name, id).
    """
    cursor_pair = _decode_tree_cursor(cursor) if cursor else None
    rbac_filter = build_table_rbac_filter(user_ctx=user_ctx, action=PermissionAction.VIEW_METADATA)
    items: List[TreeNodeItem] = []

    if node_type == "category":
        cat_stmt = select(Category).where(Category.status == "ACTIVE")
        if parent_id is None:
            cat_stmt = cat_stmt.where(Category.parent_id.is_(None))
        else:
            cat_stmt = cat_stmt.where(Category.parent_id == parent_id)

        if cursor_pair is not None:
            cat_stmt = cat_stmt.where(tuple_(Category.name, Category.id) > cursor_pair)

        cat_stmt = cat_stmt.order_by(Category.name.asc(), Category.id.asc()).limit(limit + 1)
        rows = list((await db.execute(cat_stmt)).scalars().all())
        has_more = len(rows) > limit
        page_rows = rows[:limit]

        for c in page_rows:
            sub_cnt = int(
                (
                    await db.execute(
                        select(func.count(Category.id)).where(
                            Category.parent_id == c.id,
                            Category.status == "ACTIVE",
                        )
                    )
                ).scalar_one()
                or 0
            )
            tbl_cnt_stmt = rbac_filter(
                select(func.count(CatalogTable.id))
                .join(
                    CategoryAssignment,
                    (CategoryAssignment.entity_id == CatalogTable.id)
                    & (CategoryAssignment.entity_type == EntityType.TABLE),
                )
                .where(
                    CategoryAssignment.category_id == c.id,
                    CatalogTable.status != LifecycleStatus.DELETED,
                )
            )
            tbl_cnt = int((await db.execute(tbl_cnt_stmt)).scalar_one() or 0)
            db_cnt_stmt = (
                select(func.count(DatabaseConnection.id))
                .join(
                    CategoryAssignment,
                    (CategoryAssignment.entity_id == DatabaseConnection.id)
                    & (CategoryAssignment.entity_type == EntityType.DATABASE),
                )
                .where(
                    CategoryAssignment.category_id == c.id,
                    DatabaseConnection.is_active == True,
                )
            )
            if not user_ctx.is_superadmin:
                auth_tbl_exists = exists(
                    rbac_filter(
                        select(1)
                        .select_from(CatalogTable)
                        .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
                        .where(
                            DatabaseSchema.connection_id == DatabaseConnection.id,
                            DatabaseSchema.status != LifecycleStatus.DELETED,
                            CatalogTable.status != LifecycleStatus.DELETED,
                        )
                    )
                )
                db_cnt_stmt = db_cnt_stmt.where(auth_tbl_exists)
            db_cnt = int((await db.execute(db_cnt_stmt)).scalar_one() or 0)
            total_children = sub_cnt + db_cnt + tbl_cnt
            items.append(
                TreeNodeItem(
                    id=c.id,
                    node_type="category",
                    name=c.name,
                    parent_id=c.parent_id,
                    has_children=total_children > 0,
                    child_count=total_children,
                    metadata={
                        "status": c.status or "ACTIVE",
                        "description": c.description,
                        "subcategories_count": sub_cnt,
                        "assigned_databases_count": db_cnt,
                        "assigned_tables_count": tbl_cnt,
                    },
                )
            )
    else:
        if parent_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="شناسه دسته‌بندی والد (parent_id) برای دریافت اقلام الزامی است.",
            )
        db_stmt = (
            select(
                DatabaseConnection.id,
                DatabaseConnection.name,
                DatabaseConnection.database_name,
                DatabaseConnection.engine_type,
            )
            .join(
                CategoryAssignment,
                (CategoryAssignment.entity_id == DatabaseConnection.id)
                & (CategoryAssignment.entity_type == EntityType.DATABASE),
            )
            .where(
                CategoryAssignment.category_id == parent_id,
                DatabaseConnection.is_active == True,
            )
        )
        if not user_ctx.is_superadmin:
            auth_tbl_exists = exists(
                rbac_filter(
                    select(1)
                    .select_from(CatalogTable)
                    .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
                    .where(
                        DatabaseSchema.connection_id == DatabaseConnection.id,
                        DatabaseSchema.status != LifecycleStatus.DELETED,
                        CatalogTable.status != LifecycleStatus.DELETED,
                    )
                )
            )
            db_stmt = db_stmt.where(auth_tbl_exists)
        if cursor_pair is not None:
            db_stmt = db_stmt.where(tuple_(DatabaseConnection.name, DatabaseConnection.id) > cursor_pair)
        db_stmt = db_stmt.order_by(DatabaseConnection.name.asc(), DatabaseConnection.id.asc()).limit(limit + 1)
        db_rows = (await db.execute(db_stmt)).all()

        tbl_stmt = (
            select(
                CatalogTable.id,
                CatalogTable.name,
                CatalogTable.row_count_estimate,
                DatabaseSchema.name.label("schema_name"),
                DatabaseConnection.name.label("connection_name"),
            )
            .join(
                CategoryAssignment,
                (CategoryAssignment.entity_id == CatalogTable.id)
                & (CategoryAssignment.entity_type == EntityType.TABLE),
            )
            .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
            .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
            .where(
                CategoryAssignment.category_id == parent_id,
                CatalogTable.status != LifecycleStatus.DELETED,
            )
        )
        tbl_stmt = rbac_filter(tbl_stmt)
        if cursor_pair is not None:
            tbl_stmt = tbl_stmt.where(tuple_(CatalogTable.name, CatalogTable.id) > cursor_pair)
        tbl_stmt = tbl_stmt.order_by(CatalogTable.name.asc(), CatalogTable.id.asc()).limit(limit + 1)
        tbl_rows = (await db.execute(tbl_stmt)).all()

        combined_items: List[TreeNodeItem] = []
        for did, dname, db_actual_name, engine_type in db_rows:
            combined_items.append(
                TreeNodeItem(
                    id=did,
                    node_type="database",
                    name=dname,
                    parent_id=parent_id,
                    has_children=False,
                    child_count=0,
                    metadata={
                        "database_name": db_actual_name,
                        "engine_type": engine_type.value if hasattr(engine_type, "value") else str(engine_type),
                    },
                )
            )
        for tid, tname, trows, sname, dbname in tbl_rows:
            combined_items.append(
                TreeNodeItem(
                    id=tid,
                    node_type="table",
                    name=tname,
                    parent_id=parent_id,
                    has_children=False,
                    child_count=0,
                    metadata={
                        "schema_name": sname,
                        "connection_name": dbname,
                        "row_count_estimate": trows,
                    },
                )
            )

        combined_items.sort(key=lambda item: (item.name, item.id))
        has_more = len(combined_items) > limit
        items = combined_items[:limit]

    next_cursor = _encode_tree_cursor(items[-1].name, items[-1].id) if has_more and items else None
    return PaginatedTreeResponse(items=items, next_cursor=next_cursor, has_more=has_more)


async def require_category_admin(
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> UserContext:
    if user_ctx.is_superadmin:
        return user_ctx
    deny_stmt = select(1).where(
        user_rule_matches(user_ctx),
        PermissionRule.action.in_([
            PermissionAction.MANAGE_CATEGORIES,
            PermissionAction.MANAGE_TAGS,
        ]),
        PermissionRule.effect == PermissionEffect.DENY,
    )
    if (await db.execute(deny_stmt)).scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Access to manage categories is explicitly denied.",
        )
    allow_stmt = select(1).where(
        user_rule_matches(user_ctx),
        PermissionRule.action.in_([
            PermissionAction.MANAGE_CATEGORIES,
            PermissionAction.MANAGE_TAGS,
        ]),
        PermissionRule.effect == PermissionEffect.ALLOW,
    )
    if (await db.execute(allow_stmt)).scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: User lacks MANAGE_CATEGORIES permission.",
        )
    return user_ctx


@router.post("", response_model=CategoryResponse, status_code=status.HTTP_201_CREATED, summary="Create a new category")
async def create_category(
    payload: CategoryCreateRequest,
    user_ctx: UserContext = Depends(require_category_admin),
    db: AsyncSession = Depends(get_db_session),
) -> CategoryResponse:
    if payload.parent_id:
        parent = await db.get(Category, payload.parent_id)
        if not parent:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="والد مشخص شده یافت نشد")

    cat = await CategoryService.create_category(
        session=db,
        name=payload.name,
        description=payload.description,
        parent_id=payload.parent_id,
        status=payload.status or "ACTIVE",
    )
    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user.id,
        action="CREATE_CATEGORY",
        entity_type=EntityType.CATEGORY,
        entity_id=cat.id,
        diff_jsonb={"name": cat.name, "parent_id": str(cat.parent_id) if cat.parent_id else None, "status": cat.status},
        flush=True,
    )
    await db.flush()
    return CategoryResponse(
        id=cat.id,
        name=cat.name,
        description=cat.description,
        parent_id=cat.parent_id,
        status=cat.status,
        assigned_tables_count=0,
    )


@router.put("/{category_id}", response_model=CategoryResponse, summary="Update a category")
async def update_category(
    category_id: uuid.UUID,
    payload: CategoryUpdateRequest,
    user_ctx: UserContext = Depends(require_category_admin),
    db: AsyncSession = Depends(get_db_session),
) -> CategoryResponse:
    cat = await db.get(Category, category_id)
    if not cat:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")

    if payload.parent_id != cat.parent_id:
        if payload.parent_id is not None:
            if payload.parent_id == category_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="دسته‌بندی نمی‌تواند والد خودش باشد")
            parent = await db.get(Category, payload.parent_id)
            if not parent:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="والد مشخص شده یافت نشد")
        try:
            await CategoryService.reparent_category(
                session=db,
                category_id=category_id,
                new_parent_id=payload.parent_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    old_name = cat.name
    cat.name = payload.name
    cat.description = payload.description
    cat.status = payload.status or "ACTIVE"

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user.id,
        action="UPDATE_CATEGORY",
        entity_type=EntityType.CATEGORY,
        entity_id=cat.id,
        diff_jsonb={"old_name": old_name, "new_name": cat.name, "status": cat.status},
        flush=True,
    )
    await db.flush()

    count_stmt = select(func.count(CategoryAssignment.id)).where(
        (CategoryAssignment.category_id == cat.id) & (CategoryAssignment.entity_type == EntityType.TABLE)
    )
    assign_count = (await db.execute(count_stmt)).scalar() or 0

    return CategoryResponse(
        id=cat.id,
        name=cat.name,
        description=cat.description,
        parent_id=cat.parent_id,
        status=cat.status,
        assigned_tables_count=assign_count,
    )


@router.delete("/{category_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a category")
async def delete_category(
    category_id: uuid.UUID,
    user_ctx: UserContext = Depends(require_category_admin),
    db: AsyncSession = Depends(get_db_session),
) -> None:
    cat = await db.get(Category, category_id)
    if not cat:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")

    # Safety check 1: child categories (Leaf-only deletion)
    child_count_stmt = select(func.count(Category.id)).where(Category.parent_id == category_id)
    child_count = (await db.execute(child_count_stmt)).scalar() or 0
    if child_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="امکان حذف دسته‌بندی دارای زیردسته وجود ندارد. ابتدا زیردسته‌ها را حذف یا منتقل نمایید.",
        )

    # Safety check 2: assigned databases (returns HTTP 409 Conflict)
    db_assign_stmt = select(func.count(CategoryAssignment.id)).where(
        (CategoryAssignment.category_id == category_id) & (CategoryAssignment.entity_type == EntityType.DATABASE)
    )
    db_assign_count = (await db.execute(db_assign_stmt)).scalar() or 0
    if db_assign_count > 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="امکان‌پذیر نیست: به این دسته‌بندی پایگاه داده اختصاص داده شده است.",
        )

    # Safety check 3: assigned tables (returns HTTP 400 Bad Request)
    table_assign_stmt = select(func.count(CategoryAssignment.id)).where(
        (CategoryAssignment.category_id == category_id) & (CategoryAssignment.entity_type == EntityType.TABLE)
    )
    table_assign_count = (await db.execute(table_assign_stmt)).scalar() or 0
    if table_assign_count > 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="امکان حذف دسته‌بندی دارای جداول اختصاص‌یافته وجود ندارد. ابتدا تخصیص‌های جداول را لغو نمایید.",
        )

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user.id,
        action="DELETE_CATEGORY",
        entity_type=EntityType.CATEGORY,
        entity_id=cat.id,
        diff_jsonb={"deleted_name": cat.name},
        flush=True,
    )
    await db.execute(
        delete(CategoryClosure).where(
            (CategoryClosure.ancestor_id == category_id) | (CategoryClosure.descendant_id == category_id)
        )
    )
    await CategoryService.delete_category(session=db, category_id=category_id)


@router.get("/assignments", response_model=List[CategoryAssignmentItem], summary="Get category assignments")
async def get_category_assignments(
    category_id: Optional[uuid.UUID] = Query(None, description="Filter by category ID"),
    entity_type: Optional[str] = Query(None, description="Filter by entity type (e.g. TABLE)"),
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> List[CategoryAssignmentItem]:
    stmt = (
        select(
            CategoryAssignment.id,
            CategoryAssignment.category_id,
            Category.name.label("category_name"),
            CategoryAssignment.entity_type,
            CategoryAssignment.entity_id,
            CatalogTable.name.label("table_name"),
            DatabaseSchema.name.label("schema_name"),
            DatabaseConnection.name.label("database_name"),
            CategoryAssignment.created_at,
        )
        .join(Category, Category.id == CategoryAssignment.category_id)
        .outerjoin(
            CatalogTable,
            (CatalogTable.id == CategoryAssignment.entity_id) & (CategoryAssignment.entity_type == EntityType.TABLE),
        )
        .outerjoin(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
        .outerjoin(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
        .order_by(CategoryAssignment.created_at.desc())
    )
    if category_id:
        stmt = stmt.where(CategoryAssignment.category_id == category_id)
    if entity_type:
        stmt = stmt.where(CategoryAssignment.entity_type == EntityType(entity_type))

    res = await db.execute(stmt)
    rows = res.all()
    return [
        CategoryAssignmentItem(
            id=r[0],
            category_id=r[1],
            category_name=r[2],
            entity_type=r[3].value if hasattr(r[3], "value") else str(r[3]),
            entity_id=r[4],
            table_name=r[5],
            schema_name=r[6],
            database_name=r[7],
            created_at=r[8],
        )
        for r in rows
    ]


@router.post("/assignments", status_code=status.HTTP_201_CREATED, summary="Assign entity to category")
async def assign_category(
    payload: CategoryAssignmentRequest,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_TAGS)),
    db: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    cat = await db.get(Category, payload.category_id)
    if not cat:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")

    entity_enum = EntityType(payload.entity_type)
    check_stmt = select(CategoryAssignment).where(
        CategoryAssignment.category_id == payload.category_id,
        CategoryAssignment.entity_type == entity_enum,
        CategoryAssignment.entity_id == payload.entity_id,
    )
    existing = (await db.execute(check_stmt)).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="این موجودیت پیش از این به دسته‌بندی اختصاص یافته است.",
        )

    assignment = CategoryAssignment(
        id=uuid.uuid4(),
        category_id=payload.category_id,
        entity_type=entity_enum,
        entity_id=payload.entity_id,
    )
    db.add(assignment)
    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user.id,
        action="ASSIGN_CATEGORY",
        entity_type=entity_enum,
        entity_id=payload.entity_id,
        diff_jsonb={"category_id": str(payload.category_id), "category_name": cat.name},
        flush=True,
    )
    await db.flush()

    return {
        "success": True,
        "id": str(assignment.id),
        "category_id": str(payload.category_id),
        "entity_type": payload.entity_type,
        "entity_id": str(payload.entity_id),
    }


@router.delete("/assignments/{category_id}/{entity_type}/{entity_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove assignment by compound key")
async def unassign_category(
    category_id: uuid.UUID,
    entity_type: str,
    entity_id: uuid.UUID,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_TAGS)),
    db: AsyncSession = Depends(get_db_session),
) -> None:
    entity_enum = EntityType(entity_type)
    stmt = select(CategoryAssignment).where(
        CategoryAssignment.category_id == category_id,
        CategoryAssignment.entity_type == entity_enum,
        CategoryAssignment.entity_id == entity_id,
    )
    res = await db.execute(stmt)
    assignment = res.scalar_one_or_none()
    if assignment:
        await record_audit_event(
            session=db,
            actor_username=user_ctx.user.username,
            actor_id=user_ctx.user.id,
            action="UNASSIGN_CATEGORY",
            entity_type=entity_enum,
            entity_id=entity_id,
            diff_jsonb={"category_id": str(category_id)},
            flush=True,
        )
        await db.delete(assignment)
        await db.flush()


@router.delete("/assignments/{assignment_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Remove assignment by ID")
async def unassign_category_by_id(
    assignment_id: uuid.UUID,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_TAGS)),
    db: AsyncSession = Depends(get_db_session),
) -> None:
    assignment = await db.get(CategoryAssignment, assignment_id)
    if assignment:
        await record_audit_event(
            session=db,
            actor_username=user_ctx.user.username,
            actor_id=user_ctx.user.id,
            action="UNASSIGN_CATEGORY",
            entity_type=assignment.entity_type,
            entity_id=assignment.entity_id,
            diff_jsonb={"category_id": str(assignment.category_id)},
            flush=True,
        )
        await db.delete(assignment)
        await db.flush()


@router.get("/available-tables", response_model=List[AvailableTableItem], summary="List catalog tables available for assignment")
async def list_available_tables(
    search: Optional[str] = Query(None, description="Search term for table, schema, or database"),
    limit: int = Query(50, ge=1, le=200),
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> List[AvailableTableItem]:
    stmt = (
        select(
            CatalogTable.id,
            CatalogTable.name,
            DatabaseSchema.name.label("schema_name"),
            DatabaseConnection.name.label("database_name"),
            CatalogTable.row_count_estimate,
        )
        .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
        .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
        .where(CatalogTable.status != LifecycleStatus.DELETED)
        .order_by(CatalogTable.name.asc())
        .limit(limit)
    )
    if search:
        search_filter = f"%{search}%"
        stmt = stmt.where(
            or_(
                CatalogTable.name.ilike(search_filter),
                DatabaseSchema.name.ilike(search_filter),
                DatabaseConnection.name.ilike(search_filter),
            )
        )
    rbac_filter = build_table_rbac_filter(user_ctx=user_ctx, action=PermissionAction.VIEW_METADATA)
    stmt = rbac_filter(stmt)
    res = await db.execute(stmt)
    return [
        AvailableTableItem(
            id=row[0],
            name=row[1],
            schema_name=row[2],
            database_name=row[3],
            row_count_estimate=row[4],
        )
        for row in res.all()
    ]

from __future__ import annotations

import base64
import json
from typing import Any, Dict, List, Optional, Tuple
import uuid
from sqlalchemy import (
    Float,
    Select,
    and_,
    func,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.src.api.dependencies.rbac import UserContext, build_table_rbac_filter
from backend.src.models.catalog import (
    CatalogColumn,
    CatalogTable,
    ClassificationLevel,
    DatabaseSchema,
    LifecycleStatus,
    Tag,
    TagAssignment,
)
from backend.src.models.connections import DatabaseConnection
from backend.src.models.rbac import Category, CategoryAssignment, EntityType, PermissionAction
from backend.src.services.rbac.category_service import CategoryService


class CursorData(dict):
    """Cursor dictionary that also supports unpacking like a 2-tuple (val, id)."""

    def __iter__(self):
        yield self.get("name") or self.get("val", "")
        yield uuid.UUID(str(self["id"]))

    @property
    def val(self) -> str:
        return str(self.get("val", ""))

    @property
    def id(self) -> uuid.UUID:
        return uuid.UUID(str(self["id"]))

    @property
    def name(self) -> str:
        return str(self.get("name", self.get("val", "")))

    @property
    def rows(self) -> int:
        return int(self.get("rows", 0))


def encode_cursor(
    sort_val: Any,
    row_id: uuid.UUID,
    name: Optional[str] = None,
    row_count: Optional[int] = None,
    sort_by: str = "row_count_desc",
) -> str:
    """Encodes a sort value, UUID, name and row count into an opaque URL-safe Base64 cursor."""
    row_name = name or (str(sort_val) if not isinstance(sort_val, (int, float)) else "")
    row_cnt = row_count if row_count is not None else (
        int(sort_val) if isinstance(sort_val, (int, float)) or (isinstance(sort_val, str) and sort_val.isdigit()) else 0
    )
    payload = {
        "val": str(row_cnt) if "row_count" in sort_by else row_name,
        "id": str(row_id),
        "name": row_name,
        "rows": row_cnt,
        "sort": sort_by,
    }
    return base64.b64encode(json.dumps(payload).encode("utf-8")).decode("utf-8")


def decode_cursor(cursor_str: str) -> CursorData:
    """Decodes a Base64 keyset cursor into CursorData."""
    raw = base64.b64decode(cursor_str.encode("utf-8")).decode("utf-8")
    data = json.loads(raw)
    return CursorData(data)


class SearchService:
    """
    High-performance Search and Keyset Navigation Service.
    Enforces PostgreSQL GIN to_tsquery and pg_trgm similarity with SQL-pushed RBAC.
    """

    async def search(
        self,
        session: AsyncSession,
        user_ctx: UserContext,
        query: Optional[str] = "",
        limit: int = 50,
        cursor: Optional[str] = None,
        sort_by: str = "row_count_desc",
        min_rows: Optional[int] = None,
        include_deleted: bool = False,
        database_name: Optional[str] = None,
        schema_name: Optional[str] = None,
        classification_level: Optional[str] = None,
        lifecycle_status: Optional[str] = None,
        tag_name: Optional[str] = None,
        category: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        Executes keyset-paginated search across catalog tables filtered directly in SQL by RBAC.
        When query is empty or omitted, returns all authorized tables ordered deterministically.
        """
        clean_query = (query or "").strip()

        stmt: Select = (
            select(
                CatalogTable,
                DatabaseSchema.name.label("schema_name"),
                DatabaseConnection.database_name.label("database_name"),
            )
            .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
            .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
        )

        if clean_query:
            norm_query = (
                clean_query.replace("\u064a", "\u06cc")
                .replace("\u0649", "\u06cc")
                .replace("\u0643", "\u06a9")
                .replace("\u200c", " ")
            )
            norm_query = " ".join(norm_query.split())
            ts_simple = func.plainto_tsquery("simple", norm_query)
            ts_english = func.plainto_tsquery("english", clean_query)
            ts_match = or_(
                CatalogTable.search_vector.op("@@")(ts_simple),
                CatalogTable.search_vector.op("@@")(ts_english),
            )
            norm_text_col = func.normalize_persian_text(
                func.coalesce(CatalogTable.name, "")
                + " "
                + func.coalesce(CatalogTable.approved_description, "")
                + " "
                + func.coalesce(CatalogTable.source_description, "")
            )
            trgm_match = or_(
                CatalogTable.name.ilike(f"%{clean_query}%"),
                norm_text_col.ilike(f"%{norm_query}%"),
            )
            rank_expr = (
                func.coalesce(func.ts_rank(CatalogTable.search_vector, ts_simple), 0.0)
                + func.coalesce(func.ts_rank(CatalogTable.search_vector, ts_english), 0.0)
                + func.similarity(CatalogTable.name, clean_query)
            )
            stmt = stmt.add_columns(rank_expr.label("rank_score")).where(or_(ts_match, trgm_match))
        else:
            stmt = stmt.add_columns(func.cast(0.0, Float).label("rank_score"))

        # Soft-delete filter
        if not include_deleted:
            stmt = stmt.where(
                CatalogTable.status != LifecycleStatus.DELETED,
                DatabaseSchema.status != LifecycleStatus.DELETED,
            )

        # Filters
        if database_name:
            stmt = stmt.where(
                or_(
                    DatabaseConnection.name == database_name,
                    and_(
                        DatabaseConnection.database_name.ilike(f"%{database_name}%"),
                        ~select(DatabaseConnection.id).where(DatabaseConnection.name == database_name).exists(),
                    ),
                )
            )
        if schema_name:
            stmt = stmt.where(
                or_(
                    DatabaseSchema.name == schema_name,
                    and_(
                        DatabaseSchema.name.ilike(f"%{schema_name}%"),
                        ~select(DatabaseSchema.id).where(DatabaseSchema.name == schema_name).exists(),
                    ),
                )
            )
        if lifecycle_status:
            try:
                stmt = stmt.where(CatalogTable.status == LifecycleStatus(lifecycle_status))
            except Exception:
                pass

        if classification_level:
            # Filter tables containing at least one column with matching classification
            col_class_subq = (
                select(1)
                .where(
                    CatalogColumn.table_id == CatalogTable.id,
                    CatalogColumn.classification_level == ClassificationLevel(classification_level),
                )
            )
            stmt = stmt.where(col_class_subq.exists())

        if tag_name:
            # Filter tables with matching tag name
            tag_subq = (
                select(1)
                .join(Tag, Tag.id == TagAssignment.tag_id)
                .where(
                    TagAssignment.entity_type == EntityType.TABLE,
                    TagAssignment.entity_id == CatalogTable.id,
                    Tag.name.ilike(tag_name),
                )
            )
            stmt = stmt.where(tag_subq.exists())

        if category:
            cat_id: Optional[uuid.UUID] = None
            try:
                cat_id = uuid.UUID(category)
            except ValueError:
                cat_lookup_stmt = select(Category.id).where(Category.name.ilike(category.strip()))
                cat_lookup_res = await session.execute(cat_lookup_stmt)
                cat_id = cat_lookup_res.scalar_one_or_none()

            if cat_id:
                descendant_cat_ids = await CategoryService.get_descendant_category_ids(session, cat_id)
                cat_subq = (
                    select(1)
                    .where(
                        CategoryAssignment.entity_type == EntityType.TABLE,
                        CategoryAssignment.entity_id == CatalogTable.id,
                        CategoryAssignment.category_id.in_(descendant_cat_ids),
                    )
                )
                stmt = stmt.where(cat_subq.exists())
            else:
                stmt = stmt.where(or_())

        if min_rows is not None:
            stmt = stmt.where(func.coalesce(CatalogTable.row_count_estimate, 0) >= min_rows)

        # Apply SQL-pushed RBAC filter
        rbac_filter = build_table_rbac_filter(user_ctx=user_ctx, action=PermissionAction.VIEW_METADATA)
        stmt = rbac_filter(stmt)

        # Keyset pagination condition based on sort_by
        coalesced_rows = func.coalesce(CatalogTable.row_count_estimate, 0)
        if cursor:
            try:
                cur_data = decode_cursor(cursor)
                cur_id = uuid.UUID(str(cur_data["id"]))
                cur_name = str(cur_data.get("name") or cur_data.get("val", ""))
                cur_rows = int(cur_data.get("rows", 0)) if "rows" in cur_data else (
                    int(cur_data["val"]) if str(cur_data.get("val", "")).isdigit() else 0
                )

                if sort_by == "row_count_desc":
                    stmt = stmt.where(
                        or_(
                            coalesced_rows < cur_rows,
                            and_(
                                coalesced_rows == cur_rows,
                                CatalogTable.name > cur_name,
                            ),
                            and_(
                                coalesced_rows == cur_rows,
                                CatalogTable.name == cur_name,
                                CatalogTable.id > cur_id,
                            ),
                        )
                    )
                elif sort_by == "row_count_asc":
                    stmt = stmt.where(
                        or_(
                            coalesced_rows > cur_rows,
                            and_(
                                coalesced_rows == cur_rows,
                                CatalogTable.name > cur_name,
                            ),
                            and_(
                                coalesced_rows == cur_rows,
                                CatalogTable.name == cur_name,
                                CatalogTable.id > cur_id,
                            ),
                        )
                    )
                else:  # name_asc
                    stmt = stmt.where(
                        or_(
                            CatalogTable.name > cur_name,
                            and_(CatalogTable.name == cur_name, CatalogTable.id > cur_id),
                        )
                    )
            except Exception:
                # Invalid cursor format fallback -> ignore cursor
                pass

        # Deterministic sorting for keyset cursor pagination
        if sort_by == "row_count_desc":
            stmt = stmt.order_by(
                coalesced_rows.desc(),
                CatalogTable.name.asc(),
                CatalogTable.id.asc(),
            ).limit(limit + 1)
        elif sort_by == "row_count_asc":
            stmt = stmt.order_by(
                coalesced_rows.asc(),
                CatalogTable.name.asc(),
                CatalogTable.id.asc(),
            ).limit(limit + 1)
        else:  # name_asc
            stmt = stmt.order_by(
                CatalogTable.name.asc(),
                CatalogTable.id.asc(),
            ).limit(limit + 1)

        result = await session.execute(stmt)
        rows = result.all()

        has_next_page = len(rows) > limit
        selected_rows = rows[:limit] if has_next_page else rows

        table_ids = [row[0].id for row in selected_rows]

        # Batch load tags for these tables
        tags_by_table: Dict[uuid.UUID, List[Dict[str, Any]]] = {tid: [] for tid in table_ids}
        if table_ids:
            tag_stmt = (
                select(TagAssignment.entity_id, Tag.id, Tag.name, Tag.color)
                .join(Tag, Tag.id == TagAssignment.tag_id)
                .where(
                    TagAssignment.entity_type == EntityType.TABLE,
                    TagAssignment.entity_id.in_(table_ids),
                )
            )
            tag_res = await session.execute(tag_stmt)
            for eid, tid, tname, tcolor in tag_res.all():
                if eid in tags_by_table:
                    tags_by_table[eid].append({"id": tid, "name": tname, "color": tcolor})

        items: List[Dict[str, Any]] = []
        for row in selected_rows:
            tbl: CatalogTable = row[0]
            schema_name_val: str = row[1]
            db_name_val: str = row[2]
            rank_val: float = float(row[3]) if row[3] is not None else 0.0

            items.append(
                {
                    "id": tbl.id,
                    "entity_type": "TABLE",
                    "name": tbl.name,
                    "database_name": db_name_val,
                    "schema_name": schema_name_val,
                    "table_name": None,
                    "table_type": tbl.table_type.value,
                    "source_description": tbl.source_description,
                    "approved_description": tbl.approved_description,
                    "effective_description": tbl.effective_description,
                    "rank": round(rank_val, 4),
                    "classification_level": None,
                    "status": tbl.status.value,
                    "row_count_estimate": tbl.row_count_estimate,
                    "size_bytes": tbl.size_bytes,
                    "tags": tags_by_table.get(tbl.id, []),
                    "description_drift_detected": bool(tbl.description_drift_detected),
                }
            )

        next_cursor = None
        if has_next_page and selected_rows:
            last_table: CatalogTable = selected_rows[-1][0]
            next_cursor = encode_cursor(
                sort_val=last_table.name,
                row_id=last_table.id,
                name=last_table.name,
                row_count=last_table.row_count_estimate,
                sort_by=sort_by,
            )

        page_info = {
            "has_next_page": has_next_page,
            "next_cursor": next_cursor,
            "limit": limit,
        }

        return items, page_info

    async def list_tables_by_schema(
        self,
        session: AsyncSession,
        schema_id: uuid.UUID,
        user_ctx: UserContext,
        limit: int = 50,
        cursor: Optional[str] = None,
        missing_descriptions_only: bool = False,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        Keyset-paginated listing of tables within a specific schema.
        Filtered directly in SQL using RBAC subqueries.
        """
        stmt: Select = (
            select(CatalogTable)
            .where(
                CatalogTable.schema_id == schema_id,
                CatalogTable.status != LifecycleStatus.DELETED,
            )
        )

        if missing_descriptions_only:
            stmt = stmt.where(
                or_(
                    CatalogTable.effective_description.is_(None),
                    CatalogTable.effective_description == "",
                )
            )

        rbac_filter = build_table_rbac_filter(user_ctx=user_ctx, action=PermissionAction.VIEW_METADATA)
        stmt = rbac_filter(stmt)

        if cursor:
            try:
                cursor_val, cursor_id = decode_cursor(cursor)
                stmt = stmt.where(
                    or_(
                        CatalogTable.name > cursor_val,
                        and_(CatalogTable.name == cursor_val, CatalogTable.id > cursor_id),
                    )
                )
            except Exception:
                pass

        stmt = stmt.order_by(CatalogTable.name.asc(), CatalogTable.id.asc()).limit(limit + 1)

        result = await session.execute(stmt)
        tables = result.scalars().all()

        has_next_page = len(tables) > limit
        selected_tables = tables[:limit] if has_next_page else tables

        table_ids = [t.id for t in selected_tables]
        tags_by_table: Dict[uuid.UUID, List[Dict[str, Any]]] = {tid: [] for tid in table_ids}
        if table_ids:
            tag_stmt = (
                select(TagAssignment.entity_id, Tag.id, Tag.name, Tag.color)
                .join(Tag, Tag.id == TagAssignment.tag_id)
                .where(
                    TagAssignment.entity_type == EntityType.TABLE,
                    TagAssignment.entity_id.in_(table_ids),
                )
            )
            tag_res = await session.execute(tag_stmt)
            for eid, tid, tname, tcolor in tag_res.all():
                if eid in tags_by_table:
                    tags_by_table[eid].append({"id": tid, "name": tname, "color": tcolor})

        items = [
            {
                "id": t.id,
                "schema_id": t.schema_id,
                "name": t.name,
                "table_type": t.table_type.value,
                "row_count_estimate": t.row_count_estimate,
                "size_bytes": t.size_bytes,
                "source_description": t.source_description,
                "approved_description": t.approved_description,
                "effective_description": t.effective_description,
                "ai_suggested_description": t.ai_suggested_description,
                "description_source": t.description_source,
                "curated_by_id": t.curated_by_id,
                "curated_by_username": t.curated_by_username,
                "curated_at": t.curated_at,
                "owner": t.owner,
                "status": t.status.value,
                "tags": tags_by_table.get(t.id, []),
                "description_drift_detected": bool(t.description_drift_detected),
            }
            for t in selected_tables
        ]

        next_cursor = None
        if has_next_page and selected_tables:
            last = selected_tables[-1]
            next_cursor = encode_cursor(last.name, last.id)

        page_info = {
            "has_next_page": has_next_page,
            "next_cursor": next_cursor,
            "limit": limit,
        }

        return items, page_info

    async def get_table_details(
        self,
        session: AsyncSession,
        table_id: uuid.UUID,
        user_ctx: UserContext,
    ) -> Optional[Dict[str, Any]]:
        """
        Retrieves table details including columns and active tags, verified against RBAC.
        Returns None if table does not exist or user lacks VIEW_METADATA permission.
        """
        stmt = (
            select(
                CatalogTable,
                DatabaseSchema.name.label("schema_name"),
                DatabaseConnection.database_name.label("database_name"),
                DatabaseConnection.collation.label("collation"),
            )
            .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
            .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
            .where(
                CatalogTable.id == table_id,
                CatalogTable.status != LifecycleStatus.DELETED,
            )
            .options(
                selectinload(CatalogTable.columns),
            )
        )

        rbac_filter = build_table_rbac_filter(user_ctx=user_ctx, action=PermissionAction.VIEW_METADATA)
        stmt = rbac_filter(stmt)

        result = await session.execute(stmt)
        row = result.first()
        if not row:
            return None

        tbl: CatalogTable = row[0]
        schema_name: str = row[1]
        database_name: str = row[2]
        database_collation: Optional[str] = row[3]

        # Fetch tags assigned to this table
        tag_stmt = (
            select(Tag)
            .join(TagAssignment, TagAssignment.tag_id == Tag.id)
            .where(
                TagAssignment.entity_type == EntityType.TABLE,
                TagAssignment.entity_id == table_id,
            )
        )
        tag_result = await session.execute(tag_stmt)
        table_tags = [
            {"id": tag.id, "name": tag.name, "color": tag.color, "description": tag.description}
            for tag in tag_result.scalars().all()
        ]

        # Fetch categories assigned to this table
        cat_stmt = (
            select(Category.name)
            .join(CategoryAssignment, CategoryAssignment.category_id == Category.id)
            .where(
                CategoryAssignment.entity_type == EntityType.TABLE,
                CategoryAssignment.entity_id == table_id,
            )
        )
        cat_result = await session.execute(cat_stmt)
        categories = list(cat_result.scalars().all())

        sorted_columns = sorted(
            (col for col in tbl.columns if col.status != LifecycleStatus.DELETED),
            key=lambda c: c.ordinal_position,
        )

        # Fetch tags for each column in this table
        col_ids = [col.id for col in sorted_columns]
        col_tags_map: Dict[uuid.UUID, List[Dict[str, Any]]] = {cid: [] for cid in col_ids}
        if col_ids:
            col_tag_stmt = (
                select(TagAssignment.entity_id, Tag.id, Tag.name, Tag.color)
                .join(Tag, Tag.id == TagAssignment.tag_id)
                .where(
                    TagAssignment.entity_type == EntityType.COLUMN,
                    TagAssignment.entity_id.in_(col_ids),
                )
            )
            col_tag_res = await session.execute(col_tag_stmt)
            for eid, tid, tname, tcolor in col_tag_res.all():
                if eid in col_tags_map:
                    col_tags_map[eid].append({"id": tid, "name": tname, "color": tcolor})

        columns_data = [
            {
                "id": col.id,
                "table_id": col.table_id,
                "name": col.name,
                "ordinal_position": col.ordinal_position,
                "data_type": col.data_type,
                "raw_data_type": col.raw_data_type,
                "collation": col.collation,
                "is_nullable": col.is_nullable,
                "is_primary_key": col.is_primary_key,
                "is_foreign_key": col.is_foreign_key,
                "referenced_table": col.referenced_table,
                "referenced_column": col.referenced_column,
                "default_value": col.default_value,
                "source_description": col.source_description,
                "approved_description": col.approved_description,
                "effective_description": col.effective_description,
                "ai_suggested_description": col.ai_suggested_description,
                "ai_suggested_descriptions": getattr(col, "ai_suggested_descriptions", None) or ([col.ai_suggested_description] if getattr(col, "ai_suggested_description", None) else []),
                "description_source": col.description_source,
                "curated_by_id": col.curated_by_id,
                "curated_by_username": col.curated_by_username,
                "curated_at": col.curated_at,
                "classification_level": col.classification_level.value,
                "status": col.status.value,
                "tags": col_tags_map.get(col.id, []),
            }
            for col in sorted_columns
        ]

        return {
            "id": tbl.id,
            "schema_id": tbl.schema_id,
            "schema_name": schema_name,
            "database_name": database_name,
            "name": tbl.name,
            "collation": database_collation,
            "table_type": tbl.table_type.value,
            "row_count_estimate": tbl.row_count_estimate,
            "size_bytes": tbl.size_bytes,
            "source_description": tbl.source_description,
            "approved_description": tbl.approved_description,
            "effective_description": tbl.effective_description,
            "ai_suggested_description": tbl.ai_suggested_description,
            "description_source": tbl.description_source,
            "curated_by_id": tbl.curated_by_id,
            "curated_by_username": tbl.curated_by_username,
            "curated_at": tbl.curated_at,
            "owner": tbl.owner,
            "status": tbl.status.value,
            "columns": columns_data,
            "tags": table_tags,
            "categories": categories,
            "custom_properties": tbl.custom_properties or {},
        }


search_service = SearchService()

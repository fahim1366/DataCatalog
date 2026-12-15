from __future__ import annotations

import logging
import uuid
from typing import List, Optional, Set
from sqlalchemy import text, select, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import UserContext, user_rule_matches
from backend.src.models.catalog import CatalogTable, DatabaseSchema, Tag, TagAssignment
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

logger = logging.getLogger(__name__)


class CategoryService:
    """
    High-performance business category tree traversal and hierarchical permission
    resolution service utilizing PostgreSQL 16 recursive CTE queries.
    """

    @staticmethod
    async def get_descendant_category_ids(
        session: AsyncSession, root_category_id: uuid.UUID
    ) -> List[uuid.UUID]:
        """
        Recursively traverses the category tree downwards starting from root_category_id,
        returning all descendant category UUIDs (including root_category_id itself).
        Executes in sub-millisecond latency using PostgreSQL recursive CTE.
        """
        query = text("""
            WITH RECURSIVE category_tree AS (
                SELECT id FROM categories WHERE id = :root_id
                UNION ALL
                SELECT c.id FROM categories c JOIN category_tree ct ON c.parent_id = ct.id
            )
            SELECT id FROM category_tree;
        """)
        result = await session.execute(query, {"root_id": root_category_id})
        return [row[0] for row in result.fetchall()]

    @staticmethod
    async def get_descendant_categories(
        session: AsyncSession, root_category_id: uuid.UUID
    ) -> List[Category]:
        """
        Fetches all Category model instances descending from root_category_id,
        ordered by hierarchy depth and name.
        """
        descendant_ids = await CategoryService.get_descendant_category_ids(
            session, root_category_id
        )
        if not descendant_ids:
            return []

        stmt = select(Category).where(Category.id.in_(descendant_ids))
        result = await session.execute(stmt)
        return list(result.scalars().all())

    @staticmethod
    async def get_ancestor_category_ids(
        session: AsyncSession, category_id: uuid.UUID
    ) -> List[uuid.UUID]:
        """
        Recursively traverses upwards from category_id to find all ancestor category UUIDs
        (including category_id itself).
        """
        query = text("""
            WITH RECURSIVE category_ancestors AS (
                SELECT id, parent_id FROM categories WHERE id = :cat_id
                UNION ALL
                SELECT c.id, c.parent_id FROM categories c JOIN category_ancestors ca ON c.id = ca.parent_id
            )
            SELECT id FROM category_ancestors;
        """)
        result = await session.execute(query, {"cat_id": category_id})
        return [row[0] for row in result.fetchall()]

    @staticmethod
    async def resolve_effective_permission(
        session: AsyncSession,
        user_ctx: UserContext,
        entity_type: EntityType,
        entity_id: uuid.UUID,
        action: PermissionAction = PermissionAction.VIEW_METADATA,
    ) -> PermissionEffect:
        """
        Resolves effective permission (ALLOW vs DENY) for a target entity.
        Evaluates:
        1. Superadmin bypass (always ALLOW).
        2. Unassigned roles (always DENY).
        3. Explicit DENY precedence across Database, Schema, and Table.
        4. ALLOW inheritance across Global, Database, Schema, Table, and Category Sub-Tree.
        5. PII tag restrictions.
        """
        if user_ctx.is_superadmin:
            return PermissionEffect.ALLOW

        if entity_type == EntityType.DATABASE:
            # 1. Check DENY
            deny_stmt = select(PermissionRule.id).where(
                user_rule_matches(user_ctx),
                PermissionRule.action == action,
                PermissionRule.effect == PermissionEffect.DENY,
                PermissionRule.resource_type == ResourceType.DATABASE,
                PermissionRule.resource_id == entity_id,
            )
            if (await session.execute(deny_stmt)).first() is not None:
                return PermissionEffect.DENY

            # 2. Check ALLOW
            allow_stmt = select(PermissionRule.id).where(
                user_rule_matches(user_ctx),
                PermissionRule.action == action,
                PermissionRule.effect == PermissionEffect.ALLOW,
                or_(
                    PermissionRule.resource_type == ResourceType.GLOBAL,
                    and_(
                        PermissionRule.resource_type == ResourceType.DATABASE,
                        PermissionRule.resource_id == entity_id,
                    ),
                ),
            )
            if (await session.execute(allow_stmt)).first() is not None:
                return PermissionEffect.ALLOW
            return PermissionEffect.DENY

        if entity_type == EntityType.SCHEMA:
            schema = await session.get(DatabaseSchema, entity_id)
            if not schema:
                return PermissionEffect.DENY

            # 1. Check DENY
            deny_stmt = select(PermissionRule.id).where(
                user_rule_matches(user_ctx),
                PermissionRule.action == action,
                PermissionRule.effect == PermissionEffect.DENY,
                or_(
                    and_(
                        PermissionRule.resource_type == ResourceType.DATABASE,
                        PermissionRule.resource_id == schema.connection_id,
                    ),
                    and_(
                        PermissionRule.resource_type == ResourceType.SCHEMA,
                        PermissionRule.resource_id == entity_id,
                    ),
                ),
            )
            if (await session.execute(deny_stmt)).first() is not None:
                return PermissionEffect.DENY

            # 2. Check ALLOW
            allow_stmt = select(PermissionRule.id).where(
                user_rule_matches(user_ctx),
                PermissionRule.action == action,
                PermissionRule.effect == PermissionEffect.ALLOW,
                or_(
                    PermissionRule.resource_type == ResourceType.GLOBAL,
                    and_(
                        PermissionRule.resource_type == ResourceType.DATABASE,
                        PermissionRule.resource_id == schema.connection_id,
                    ),
                    and_(
                        PermissionRule.resource_type == ResourceType.SCHEMA,
                        PermissionRule.resource_id == entity_id,
                    ),
                ),
            )
            if (await session.execute(allow_stmt)).first() is not None:
                return PermissionEffect.ALLOW
            return PermissionEffect.DENY

        if entity_type == EntityType.TABLE:
            # 1. Fetch table and parent schema / connection info
            tbl_stmt = (
                select(CatalogTable, DatabaseSchema)
                .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
                .where(CatalogTable.id == entity_id)
            )
            res = await session.execute(tbl_stmt)
            row = res.first()
            if not row:
                return PermissionEffect.DENY

            table, schema = row
            connection_id = schema.connection_id
            schema_id = schema.id
            table_id = table.id

            # 2. Gather table category assignments and all ancestor category UUIDs
            cat_assign_stmt = select(CategoryAssignment.category_id).where(
                CategoryAssignment.entity_type == EntityType.TABLE,
                CategoryAssignment.entity_id == table_id,
            )
            cat_assign_res = await session.execute(cat_assign_stmt)
            assigned_cat_ids = list(cat_assign_res.scalars().all())

            all_ancestor_ids: Set[uuid.UUID] = set()
            for cat_id in assigned_cat_ids:
                ancestors = await CategoryService.get_ancestor_category_ids(
                    session, cat_id
                )
                all_ancestor_ids.update(ancestors)

            # 3. Check for explicit DENY rules (Database, Schema, Table, Category)
            # Child/Table DENY and inherited Category DENY take absolute priority over ALLOW.
            deny_conditions = [
                and_(
                    PermissionRule.resource_type == ResourceType.DATABASE,
                    PermissionRule.resource_id == connection_id,
                ),
                and_(
                    PermissionRule.resource_type == ResourceType.SCHEMA,
                    PermissionRule.resource_id == schema_id,
                ),
                and_(
                    PermissionRule.resource_type == ResourceType.TABLE,
                    PermissionRule.resource_id == table_id,
                ),
            ]
            if all_ancestor_ids:
                deny_conditions.append(
                    and_(
                        PermissionRule.resource_type == ResourceType.CATEGORY,
                        PermissionRule.resource_id.in_(list(all_ancestor_ids)),
                    )
                )

            deny_stmt = (
                select(PermissionRule.id)
                .where(
                    user_rule_matches(user_ctx),
                    PermissionRule.action == action,
                    PermissionRule.effect == PermissionEffect.DENY,
                    or_(*deny_conditions),
                )
            )
            deny_res = await session.execute(deny_stmt)
            if deny_res.first() is not None:
                return PermissionEffect.DENY

            # 4. Check for direct ALLOW rules (GLOBAL, DATABASE, SCHEMA, TABLE)
            direct_allow_stmt = (
                select(PermissionRule.id)
                .where(
                    user_rule_matches(user_ctx),
                    PermissionRule.action == action,
                    PermissionRule.effect == PermissionEffect.ALLOW,
                    or_(
                        PermissionRule.resource_type == ResourceType.GLOBAL,
                        and_(
                            PermissionRule.resource_type == ResourceType.DATABASE,
                            PermissionRule.resource_id == connection_id,
                        ),
                        and_(
                            PermissionRule.resource_type == ResourceType.SCHEMA,
                            PermissionRule.resource_id == schema_id,
                        ),
                        and_(
                            PermissionRule.resource_type == ResourceType.TABLE,
                            PermissionRule.resource_id == table_id,
                        ),
                    ),
                )
            )
            direct_allow_res = await session.execute(direct_allow_stmt)
            has_allow = direct_allow_res.first() is not None

            # 5. Check for Category Sub-Tree ALLOW rules if not already allowed
            if not has_allow and all_ancestor_ids:
                cat_rule_stmt = select(PermissionRule.id).where(
                    user_rule_matches(user_ctx),
                    PermissionRule.action == action,
                    PermissionRule.effect == PermissionEffect.ALLOW,
                    PermissionRule.resource_type == ResourceType.CATEGORY,
                    PermissionRule.resource_id.in_(list(all_ancestor_ids)),
                )
                cat_rule_res = await session.execute(cat_rule_stmt)
                if cat_rule_res.first() is not None:
                    has_allow = True

            if not has_allow:
                return PermissionEffect.DENY

            # 6. Check PII Tag restrictions
            pii_stmt = (
                select(TagAssignment.id)
                .join(Tag, Tag.id == TagAssignment.tag_id)
                .where(
                    TagAssignment.entity_type == EntityType.TABLE,
                    TagAssignment.entity_id == table_id,
                    Tag.name == "PII",
                )
            )
            pii_res = await session.execute(pii_stmt)
            if pii_res.first() is not None:
                # Allowed if user has GLOBAL VIEW_METADATA, EDIT_DESCRIPTION, MANAGE_TAGS,
                # or explicit table/category ALLOW rule
                pii_bypass_stmt = select(PermissionRule.id).where(
                    user_rule_matches(user_ctx),
                    PermissionRule.effect == PermissionEffect.ALLOW,
                    or_(
                        and_(
                            PermissionRule.action == PermissionAction.VIEW_METADATA,
                            PermissionRule.resource_type == ResourceType.GLOBAL,
                        ),
                        PermissionRule.action.in_([
                            PermissionAction.EDIT_DESCRIPTION,
                            PermissionAction.MANAGE_TAGS,
                        ]),
                        and_(
                            PermissionRule.resource_type == ResourceType.TABLE,
                            PermissionRule.resource_id == table_id,
                        ),
                        and_(
                            PermissionRule.resource_type == ResourceType.CATEGORY,
                            PermissionRule.resource_id.in_(list(all_ancestor_ids)) if all_ancestor_ids else text("1=0"),
                        ),
                    ),
                )
                pii_bypass_res = await session.execute(pii_bypass_stmt)
                if pii_bypass_res.first() is None:
                    return PermissionEffect.DENY

            return PermissionEffect.ALLOW

        # Fallback for non-table entities
        return PermissionEffect.DENY

    @staticmethod
    async def create_category(
        session: AsyncSession,
        name: str,
        description: Optional[str] = None,
        parent_id: Optional[uuid.UUID] = None,
        status: str = "ACTIVE",
    ) -> Category:
        """Creates a Category and atomically populates its category_closure ancestor links."""
        if parent_id is not None:
            parent = await session.get(Category, parent_id)
            if parent is None:
                raise ValueError(f"Parent category '{parent_id}' not found")

        cat = Category(
            id=uuid.uuid4(),
            name=name,
            description=description,
            parent_id=parent_id,
            status=status,
        )
        session.add(cat)
        await session.flush()

        # Self link (depth 0)
        session.add(CategoryClosure(ancestor_id=cat.id, descendant_id=cat.id, depth=0))

        # Copy all ancestor links from parent_id with depth + 1
        if parent_id is not None:
            await session.execute(
                text(
                    """
                    INSERT INTO category_closure (ancestor_id, descendant_id, depth)
                    SELECT ancestor_id, :new_id, depth + 1
                    FROM category_closure
                    WHERE descendant_id = :parent_id
                    ON CONFLICT (ancestor_id, descendant_id) DO NOTHING
                    """
                ),
                {"new_id": cat.id, "parent_id": parent_id},
            )
        await session.flush()
        return cat

    @staticmethod
    async def reparent_category(
        session: AsyncSession,
        category_id: uuid.UUID,
        new_parent_id: Optional[uuid.UUID],
    ) -> Category:
        """Moves a category subtree under new_parent_id, rejecting cycles and updating category_closure."""
        cat = await session.get(Category, category_id)
        if cat is None:
            raise ValueError(f"Category '{category_id}' not found")

        if new_parent_id is not None:
            if new_parent_id == category_id:
                raise ValueError("Cannot reparent a category to itself (cycle detected)")
            cycle_check = await session.execute(
                select(1).where(
                    CategoryClosure.ancestor_id == category_id,
                    CategoryClosure.descendant_id == new_parent_id,
                )
            )
            if cycle_check.scalar_one_or_none() is not None:
                raise ValueError("Cannot reparent a category under one of its own descendants (cycle detected)")

            parent = await session.get(Category, new_parent_id)
            if parent is None:
                raise ValueError(f"Target parent category '{new_parent_id}' not found")

        # 1. Delete old ancestor links where descendant is in subtree and ancestor is outside subtree
        await session.execute(
            text(
                """
                DELETE FROM category_closure
                WHERE descendant_id IN (
                    SELECT descendant_id FROM category_closure WHERE ancestor_id = :cat_id
                )
                AND ancestor_id NOT IN (
                    SELECT descendant_id FROM category_closure WHERE ancestor_id = :cat_id
                )
                """
            ),
            {"cat_id": category_id},
        )

        # 2. Update parent_id
        cat.parent_id = new_parent_id
        await session.flush()

        # 3. Insert cross-product of new_parent_id's ancestors x category_id's descendants
        if new_parent_id is not None:
            await session.execute(
                text(
                    """
                    INSERT INTO category_closure (ancestor_id, descendant_id, depth)
                    SELECT a.ancestor_id, d.descendant_id, a.depth + 1 + d.depth
                    FROM category_closure a
                    CROSS JOIN category_closure d
                    WHERE a.descendant_id = :new_parent_id
                      AND d.ancestor_id = :cat_id
                    ON CONFLICT (ancestor_id, descendant_id) DO NOTHING
                    """
                ),
                {"new_parent_id": new_parent_id, "cat_id": category_id},
            )
        await session.flush()
        return cat

    @staticmethod
    async def delete_category(
        session: AsyncSession,
        category_id: uuid.UUID,
    ) -> None:
        """Deletes a category (category_closure rows cascade via ON DELETE CASCADE)."""
        cat = await session.get(Category, category_id)
        if cat is None:
            raise ValueError(f"Category '{category_id}' not found")
        await session.delete(cat)
        await session.flush()


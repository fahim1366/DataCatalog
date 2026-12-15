from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.src.models.base import Base

if TYPE_CHECKING:
    from backend.src.models.identity import Group, Role, User


class PermissionAction(str, enum.Enum):
    VIEW_METADATA = "VIEW_METADATA"
    EDIT_DESCRIPTION = "EDIT_DESCRIPTION"
    MANAGE_TAGS = "MANAGE_TAGS"
    MANAGE_CATEGORIES = "MANAGE_CATEGORIES"
    MANAGE_CONNECTIONS = "MANAGE_CONNECTIONS"
    MANAGE_USERS = "MANAGE_USERS"
    MANAGE_ROLES = "MANAGE_ROLES"
    MANAGE_SCHEDULES = "MANAGE_SCHEDULES"
    VIEW_AUDIT_LOGS = "VIEW_AUDIT_LOGS"
    EXPORT_REPORTS = "EXPORT_REPORTS"
    MANAGE_DB_USERS = "MANAGE_DB_USERS"


class PermissionEffect(str, enum.Enum):
    ALLOW = "ALLOW"
    DENY = "DENY"


class ResourceType(str, enum.Enum):
    GLOBAL = "GLOBAL"
    DATABASE = "DATABASE"
    SCHEMA = "SCHEMA"
    TABLE = "TABLE"
    COLUMN = "COLUMN"
    CATEGORY = "CATEGORY"


class EntityType(str, enum.Enum):
    DATABASE = "DATABASE"
    SCHEMA = "SCHEMA"
    TABLE = "TABLE"
    COLUMN = "COLUMN"
    USER = "USER"
    ROLE = "ROLE"
    CATEGORY = "CATEGORY"
    KNOWLEDGE_DOCUMENT = "KNOWLEDGE_DOCUMENT"


class PermissionRule(Base):
    __tablename__ = "permission_rules"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    role_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("roles.id", ondelete="CASCADE"),
        nullable=True,
    )
    user_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    group_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("groups.id", ondelete="CASCADE"),
        nullable=True,
    )
    resource_type: Mapped[ResourceType] = mapped_column(
        Enum(ResourceType, name="resource_type_enum"), nullable=False
    )
    resource_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    action: Mapped[PermissionAction] = mapped_column(
        Enum(PermissionAction, name="permission_action_enum"), nullable=False
    )
    effect: Mapped[PermissionEffect] = mapped_column(
        Enum(PermissionEffect, name="permission_effect_enum"),
        nullable=False,
        default=PermissionEffect.ALLOW,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )

    role: Mapped[Optional["Role"]] = relationship("Role", back_populates="permission_rules", foreign_keys=[role_id])
    user: Mapped[Optional["User"]] = relationship("User", back_populates="permission_rules", foreign_keys=[user_id])
    group: Mapped[Optional["Group"]] = relationship("Group", back_populates="permission_rules", foreign_keys=[group_id])

    __table_args__ = (
        CheckConstraint(
            "role_id IS NOT NULL OR user_id IS NOT NULL OR group_id IS NOT NULL",
            name="ck_perm_rules_has_principal",
        ),
        Index(
            "uq_perm_rules_distinct",
            text("COALESCE(role_id, '00000000-0000-0000-0000-000000000000')"),
            text("COALESCE(user_id, '00000000-0000-0000-0000-000000000000')"),
            text("COALESCE(group_id, '00000000-0000-0000-0000-000000000000')"),
            "resource_type",
            text("COALESCE(resource_id, '00000000-0000-0000-0000-000000000000')"),
            "action",
            unique=True,
        ),
        Index(
            "idx_perm_rules_eval",
            "role_id",
            "action",
            "effect",
            "resource_type",
            "resource_id",
        ),
        Index(
            "idx_perm_rules_user_eval",
            "user_id",
            "action",
            "effect",
            "resource_type",
            "resource_id",
        ),
        Index(
            "idx_perm_rules_group_eval",
            "group_id",
            "action",
            "effect",
            "resource_type",
            "resource_id",
        ),
    )


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    parent_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="CASCADE"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(50), nullable=False, default="ACTIVE", server_default="ACTIVE"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )

    parent: Mapped[Optional["Category"]] = relationship(
        "Category",
        remote_side=[id],
        back_populates="children",
    )
    children: Mapped[List["Category"]] = relationship(
        "Category",
        back_populates="parent",
        cascade="all, delete-orphan",
    )
    assignments: Mapped[List["CategoryAssignment"]] = relationship(
        "CategoryAssignment", back_populates="category", cascade="all, delete-orphan"
    )


class CategoryAssignment(Base):
    __tablename__ = "category_assignments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    category_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="CASCADE"),
        nullable=False,
    )
    entity_type: Mapped[EntityType] = mapped_column(
        Enum(EntityType, name="entity_type_enum"), nullable=False
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )

    category: Mapped["Category"] = relationship(
        "Category", back_populates="assignments"
    )

    __table_args__ = (
        UniqueConstraint(
            "category_id", "entity_type", "entity_id", name="uq_cat_assign"
        ),
        Index("idx_cat_assign_lookup", "entity_type", "entity_id", "category_id"),
    )


class CategoryClosure(Base):
    """Transitive closure table for O(1) category hierarchy RBAC and ancestry lookups."""

    __tablename__ = "category_closure"

    ancestor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
    )
    descendant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("categories.id", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
    )
    depth: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        CheckConstraint("depth >= 0", name="ck_category_closure_depth_non_negative"),
        Index("idx_category_closure_descendant_ancestor", "descendant_id", "ancestor_id"),
        Index("idx_category_closure_ancestor_depth", "ancestor_id", "depth", "descendant_id"),
    )

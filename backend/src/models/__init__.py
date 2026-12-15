from backend.src.models.ai_embeddings import (
    CatalogTableEmbedding,
    KnowledgeDocument,
    KnowledgeDocumentChunk,
    KnowledgeDocumentStatus,
    KnowledgeScopeType,
)
from backend.src.models.async_jobs import AsyncJob, AsyncJobStatus, AsyncJobType
from backend.src.models.audit import AuditLog
from backend.src.models.base import Base
from backend.src.models.catalog import (
    CatalogColumn,
    CatalogTable,
    ClassificationLevel,
    DatabaseSchema,
    LifecycleStatus,
    TableType,
    Tag,
    TagAssignment,
)
from backend.src.models.connections import (
    DatabaseConnection,
    DatabaseEngine,
    DbUserAnnotation,
    SyncSchedule,
)
from backend.src.models.identity import Group, GroupRole, Role, User, UserGroup, UserRole, UserStatus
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
from backend.src.models.statistics import TableStatisticsHistory
from backend.src.models.sync_jobs import SyncJob, SyncJobStatus, SyncTriggerType
from backend.src.models.versioning import (
    SchemaChangeLog,
    SchemaChangeType,
    TableVersion,
)

__all__ = [
    "Base",
    # Identity
    "User",
    "Role",
    "UserRole",
    "Group",
    "UserGroup",
    "GroupRole",
    "UserStatus",
    # RBAC
    "PermissionRule",
    "PermissionAction",
    "PermissionEffect",
    "ResourceType",
    "Category",
    "CategoryAssignment",
    "CategoryClosure",
    "EntityType",
    # Connections
    "DatabaseConnection",
    "DatabaseEngine",
    "DbUserAnnotation",
    "SyncSchedule",
    # Sync Jobs & Statistics
    "SyncJob",
    "SyncJobStatus",
    "SyncTriggerType",
    "TableStatisticsHistory",
    # Catalog
    "DatabaseSchema",
    "CatalogTable",
    "CatalogColumn",
    "TableType",
    "LifecycleStatus",
    "ClassificationLevel",
    "Tag",
    "TagAssignment",
    # Versioning
    "TableVersion",
    "SchemaChangeLog",
    "SchemaChangeType",
    # Audit
    "AuditLog",
    # AI Embeddings
    "CatalogTableEmbedding",
    "KnowledgeDocument",
    "KnowledgeDocumentChunk",
    "KnowledgeDocumentStatus",
    "KnowledgeScopeType",
    # Async Jobs
    "AsyncJob",
    "AsyncJobType",
    "AsyncJobStatus",
]

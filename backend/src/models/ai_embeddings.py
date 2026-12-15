from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, List, Optional

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import UserDefinedType

from backend.src.models.base import Base

if TYPE_CHECKING:
    from backend.src.models.catalog import CatalogTable
    from backend.src.models.identity import User


class VectorType(UserDefinedType):
    """Lightweight SQLAlchemy type mapping for pgvector `vector(dim)`."""

    cache_ok = True

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: Any) -> str:
        return f"vector({self.dim})"


class CatalogTableEmbedding(Base):
    """Stores vector embeddings and structured metadata documents for catalog tables."""

    __tablename__ = "catalog_table_embeddings"

    table_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("catalog_tables.id", ondelete="CASCADE"),
        primary_key=True,
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    document_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_jsonb: Mapped[List[float]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    embedding_vec: Mapped[Optional[Any]] = mapped_column(
        VectorType(1024),
        nullable=True,
        deferred=True,
    )
    model_name: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
        onupdate=text("clock_timestamp()"),
    )

    table: Mapped["CatalogTable"] = relationship("CatalogTable")


class KnowledgeScopeType(str, enum.Enum):
    GLOBAL = "GLOBAL"
    DATABASE = "DATABASE"
    SCHEMA = "SCHEMA"
    CATEGORY = "CATEGORY"


class KnowledgeDocumentStatus(str, enum.Enum):
    PENDING = "PENDING"
    INDEXING = "INDEXING"
    READY = "READY"
    FAILED = "FAILED"


class KnowledgeDocument(Base):
    """Project knowledge document (PDF, DOCX, MD, TXT) scoped by RBAC."""

    __tablename__ = "knowledge_documents"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('GLOBAL', 'DATABASE', 'SCHEMA', 'CATEGORY')",
            name="ck_knowledge_documents_scope_type",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'INDEXING', 'READY', 'FAILED')",
            name="ck_knowledge_documents_status",
        ),
        CheckConstraint(
            "(scope_type = 'GLOBAL' AND scope_id IS NULL) OR (scope_type <> 'GLOBAL' AND scope_id IS NOT NULL)",
            name="ck_knowledge_documents_global_scope_id",
        ),
        Index("ix_knowledge_documents_scope", "scope_type", "scope_id"),
        Index("ix_knowledge_documents_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(512), nullable=False)
    scope_type: Mapped[str] = mapped_column(String(20), nullable=False)
    scope_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=KnowledgeDocumentStatus.PENDING.value,
        server_default=text("'PENDING'"),
    )
    chunk_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    uploaded_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
        onupdate=text("clock_timestamp()"),
    )

    uploaded_by: Mapped[Optional["User"]] = relationship("User", foreign_keys=[uploaded_by_id])
    chunks: Mapped[List["KnowledgeDocumentChunk"]] = relationship(
        "KnowledgeDocumentChunk",
        back_populates="document",
        cascade="all, delete-orphan",
    )


class KnowledgeDocumentChunk(Base):
    """Indexed text chunk belonging to a KnowledgeDocument."""

    __tablename__ = "knowledge_document_chunks"
    __table_args__ = (
        Index("uq_knowledge_chunks_doc_idx", "document_id", "chunk_index", unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    page_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    content_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_jsonb: Mapped[List[float]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    embedding_vec: Mapped[Optional[Any]] = mapped_column(
        VectorType(1024),
        nullable=True,
        deferred=True,
    )
    search_vector: Mapped[Optional[Any]] = mapped_column(
        TSVECTOR,
        nullable=True,
        deferred=True,
    )

    document: Mapped["KnowledgeDocument"] = relationship("KnowledgeDocument", back_populates="chunks")

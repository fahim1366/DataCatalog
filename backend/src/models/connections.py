from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.src.models.base import Base

if TYPE_CHECKING:
    from backend.src.models.catalog import DatabaseSchema
    from backend.src.models.identity import User
    from backend.src.models.sync_jobs import SyncJob


class DatabaseEngine(str, enum.Enum):
    POSTGRESQL = "POSTGRESQL"
    MSSQL = "MSSQL"
    ORACLE = "ORACLE"
    MYSQL = "MYSQL"
    CLICKHOUSE = "CLICKHOUSE"
    MONGODB = "MONGODB"


class DatabaseConnection(Base):
    __tablename__ = "database_connections"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    name: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    engine_type: Mapped[DatabaseEngine] = mapped_column(
        Enum(DatabaseEngine, name="database_engine_enum", create_type=False),
        nullable=False,
    )
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    database_name: Mapped[str] = mapped_column(String(255), nullable=False)
    default_schema: Mapped[Optional[str]] = mapped_column(
        String(100), nullable=True
    )
    collation: Mapped[Optional[str]] = mapped_column(
        "collation", String(128), nullable=True, quote=True
    )
    owner: Mapped[str] = mapped_column(String(255), nullable=False)
    kek_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    encrypted_dek: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    encrypted_credentials: Mapped[bytes] = mapped_column(
        LargeBinary, nullable=False
    )
    custom_params: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    assigned_expert_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    assigned_expert_name: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True
    )
    assigned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("clock_timestamp()"),
        onupdate=text("clock_timestamp()"),
    )

    sync_schedule: Mapped[Optional["SyncSchedule"]] = relationship(
        "SyncSchedule",
        back_populates="connection",
        uselist=False,
        cascade="all, delete-orphan",
    )
    schemas: Mapped[List["DatabaseSchema"]] = relationship(
        "DatabaseSchema",
        back_populates="connection",
        cascade="all, delete-orphan",
    )
    sync_jobs: Mapped[List["SyncJob"]] = relationship(
        "SyncJob",
        back_populates="connection",
        cascade="all, delete-orphan",
    )
    assigned_expert: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[assigned_expert_id]
    )
    user_annotations: Mapped[List["DbUserAnnotation"]] = relationship(
        "DbUserAnnotation",
        back_populates="connection",
        cascade="all, delete-orphan",
    )


class SyncSchedule(Base):
    __tablename__ = "sync_schedules"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("database_connections.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    cron_expression: Mapped[str] = mapped_column(String(100), nullable=False)
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    circuit_state: Mapped[str] = mapped_column(
        String(20), nullable=False, default="CLOSED", server_default=text("'CLOSED'")
    )
    cooldown_until: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_run_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_run_status: Mapped[Optional[str]] = mapped_column(
        String(50), nullable=True
    )
    last_run_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    next_run_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("clock_timestamp()"),
        onupdate=text("clock_timestamp()"),
    )

    connection: Mapped["DatabaseConnection"] = relationship(
        "DatabaseConnection", back_populates="sync_schedule"
    )
    sync_jobs: Mapped[List["SyncJob"]] = relationship(
        "SyncJob", back_populates="schedule"
    )


class DbUserAnnotation(Base):
    __tablename__ = "db_user_annotations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("database_connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    db_username: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    updated_by_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=text("clock_timestamp()"),
        onupdate=text("clock_timestamp()"),
        nullable=False,
    )

    connection: Mapped["DatabaseConnection"] = relationship(
        "DatabaseConnection", back_populates="user_annotations"
    )
    updated_by: Mapped[Optional["User"]] = relationship(
        "User", foreign_keys=[updated_by_id]
    )

    __table_args__ = (
        UniqueConstraint(
            "connection_id",
            "db_username",
            name="uq_db_user_annotations_conn_user",
        ),
        Index("ix_db_user_annotations_connection_id", "connection_id"),
    )


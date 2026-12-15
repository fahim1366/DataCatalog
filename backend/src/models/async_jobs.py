from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import DateTime, Enum as SAEnum, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.src.models.base import Base


class AsyncJobType(str, enum.Enum):
    CATALOG_EXPORT = "CATALOG_EXPORT"
    AI_DESCRIPTION_GEN = "AI_DESCRIPTION_GEN"


class AsyncJobStatus(str, enum.Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


class AsyncJob(Base):
    """Durable background job record for async Celery catalog exports and AI description generation."""

    __tablename__ = "async_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("uuid_generate_v4()"),
    )
    job_type: Mapped[AsyncJobType] = mapped_column(
        SAEnum(AsyncJobType, name="async_job_type_enum", create_type=False),
        nullable=False,
    )
    status: Mapped[AsyncJobStatus] = mapped_column(
        SAEnum(AsyncJobStatus, name="async_job_status_enum", create_type=False),
        nullable=False,
        default=AsyncJobStatus.PENDING,
        server_default=text("'PENDING'"),
    )
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    target_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    params_json: Mapped[Dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    progress_current: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    progress_total: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    result_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    result_meta_json: Mapped[Optional[Dict[str, Any]]] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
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

    __table_args__ = (
        Index("idx_async_jobs_user_created", "created_by_user_id", created_at.desc()),
        Index(
            "idx_async_jobs_status_expires",
            "status",
            "expires_at",
            postgresql_where=text("status = 'COMPLETED'"),
        ),
    )

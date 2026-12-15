from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, status
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import (
    UserContext,
    require_permission,
)
from backend.src.api.v1.connections import record_audit_event, sanitize_uri_credentials
from backend.src.core.database import get_db_session
from backend.src.core.ssrf import validate_target_host
from backend.src.models.connections import DatabaseConnection, DbUserAnnotation
from backend.src.models.rbac import EntityType, PermissionAction
from backend.src.services.connectors.registry import default_connector_registry
from backend.src.services.crypto.envelope import EnvelopeEncryptionService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/connections", tags=["Database Users"])


class DatabaseUserResponse(BaseModel):
    oid: str
    username: str
    can_login: bool
    is_superuser: bool
    can_create_db: bool
    can_create_role: bool
    connection_limit: int
    valid_until: Optional[str] = None
    member_of_roles: List[str] = Field(default_factory=list)
    active_sessions: int = 0
    description: Optional[str] = None


class DbUserMonitorResponse(BaseModel):
    connection_id: uuid.UUID
    server_host: str
    server_port: int
    engine_type: str
    database_name: str
    assigned_expert_id: Optional[uuid.UUID] = None
    assigned_expert_name: Optional[str] = None
    assigned_at: Optional[datetime] = None
    users: List[DatabaseUserResponse] = Field(default_factory=list)


class UpdateDbUserDescriptionRequest(BaseModel):
    description: Optional[str] = None


class DbUserDescriptionResponse(BaseModel):
    connection_id: uuid.UUID
    db_username: str
    description: Optional[str] = None
    updated_by_id: Optional[uuid.UUID] = None
    updated_at: datetime


def _build_connector_config(conn: DatabaseConnection) -> Dict[str, Any]:
    crypto = EnvelopeEncryptionService()
    creds = crypto.decrypt_credentials(conn.encrypted_dek, conn.encrypted_credentials)
    config: Dict[str, Any] = {
        "host": conn.host,
        "port": conn.port,
        "database_name": conn.database_name,
        "custom_params": conn.custom_params or {},
        "username": creds.get("username", ""),
        "password": creds.get("password", ""),
    }
    del creds  # Ephemeral memory zeroing
    return config


@router.get(
    "/{connection_id}/db-users",
    response_model=DbUserMonitorResponse,
    summary="Fetch live database users and governance metadata for a connection",
)
async def get_database_users(
    connection_id: uuid.UUID,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_DB_USERS)),
    db: AsyncSession = Depends(get_db_session),
) -> DbUserMonitorResponse:
    """
    Introspects target database catalog to list all users, roles, login states,
    assigned roles, and active sessions.
    Requires MANAGE_DB_USERS administrative permission.
    """
    conn = await db.get(DatabaseConnection, connection_id)
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"پایگاه داده با شناسه '{connection_id}' یافت نشد.",
        )

    validate_target_host(conn.host)

    try:
        config = _build_connector_config(conn)
        connector = default_connector_registry.create_connector(conn.engine_type, config)
    except Exception as exc:
        safe_err = sanitize_uri_credentials(str(exc))
        logger.error("Failed to initialize connector for %s: %s", connection_id, safe_err)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"امکان برقراری ارتباط با درایور پایگاه داده وجود ندارد: {safe_err}",
        )

    if not hasattr(connector, "extract_database_users"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"قابلیت پایش کاربران برای موتور پایگاه داده '{conn.engine_type.value}' پیاده‌سازی نشده است.",
        )

    try:
        async with connector:
            users_raw = await connector.extract_database_users()

        ann_result = await db.execute(
            select(DbUserAnnotation.db_username, DbUserAnnotation.description).where(
                DbUserAnnotation.connection_id == connection_id
            )
        )
        desc_map = {row[0]: row[1] for row in ann_result.all()}

        enriched_users = [
            DatabaseUserResponse(**u, description=desc_map.get(u.get("username", "")))
            for u in users_raw
        ]
        return DbUserMonitorResponse(
            connection_id=conn.id,
            server_host=conn.host,
            server_port=conn.port,
            engine_type=conn.engine_type.value,
            database_name=conn.database_name,
            assigned_expert_id=conn.assigned_expert_id,
            assigned_expert_name=conn.assigned_expert_name,
            assigned_at=conn.assigned_at,
            users=enriched_users,
        )
    except asyncio.TimeoutError:
        logger.error("Timeout extracting database users for connection %s", connection_id)
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="زمان انتظار برای استخراج کاربران از پایگاه داده به پایان رسید (Timeout). لطفاً از دسترس‌پذیری سرور پایگاه داده اطمینان حاصل کنید.",
        )
    except Exception as exc:
        raw_err = str(exc).strip() or type(exc).__name__
        safe_err = sanitize_uri_credentials(raw_err)
        logger.error("Error extracting database users for connection %s: %s", connection_id, safe_err)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"خطا در استخراج کاربران پایگاه داده: {safe_err}",
        )


@router.patch(
    "/{connection_id}/db-users/{db_username}/description",
    response_model=DbUserDescriptionResponse,
    summary="Upsert governance description for a specific database user",
)
async def update_db_user_description(
    connection_id: uuid.UUID,
    payload: UpdateDbUserDescriptionRequest,
    db_username: str = Path(..., min_length=1, max_length=255),
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_DB_USERS)),
    db: AsyncSession = Depends(get_db_session),
) -> DbUserDescriptionResponse:
    """Upserts a per-database-user governance note and records an immutable AuditLog diff."""
    conn = await db.get(DatabaseConnection, connection_id)
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"پایگاه داده با شناسه '{connection_id}' یافت نشد.",
        )

    existing_stmt = select(DbUserAnnotation.description).where(
        DbUserAnnotation.connection_id == connection_id,
        DbUserAnnotation.db_username == db_username,
    )
    old_description = (await db.execute(existing_stmt)).scalar_one_or_none()

    cleaned_desc = payload.description.strip() if payload.description else None
    if cleaned_desc == "":
        cleaned_desc = None

    now_utc = datetime.now(timezone.utc)
    upsert_stmt = (
        pg_insert(DbUserAnnotation)
        .values(
            id=uuid.uuid4(),
            connection_id=connection_id,
            db_username=db_username,
            description=cleaned_desc,
            updated_by_id=user_ctx.user_id,
            updated_at=now_utc,
        )
        .on_conflict_do_update(
            constraint="uq_db_user_annotations_conn_user",
            set_={
                "description": cleaned_desc,
                "updated_by_id": user_ctx.user_id,
                "updated_at": now_utc,
            },
        )
    )
    await db.execute(upsert_stmt)

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user_id,
        action="UPDATE_DB_USER_DESCRIPTION",
        entity_type=EntityType.DATABASE,
        entity_id=connection_id,
        diff_jsonb={
            "db_username": db_username,
            "old": {"description": old_description},
            "new": {"description": cleaned_desc},
        },
        flush=True,
    )
    await db.commit()

    return DbUserDescriptionResponse(
        connection_id=connection_id,
        db_username=db_username,
        description=cleaned_desc,
        updated_by_id=user_ctx.user_id,
        updated_at=now_utc,
    )

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import ipaddress
import logging
import re
import socket
import uuid
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.src.api.dependencies.rbac import (
    UserContext,
    get_current_user,
    require_permission,
    user_rule_matches,
)
from backend.src.core.config import settings
from backend.src.core.database import get_db_session
from backend.src.core.ssrf import validate_target_host
from backend.src.models.connections import DatabaseConnection, DatabaseEngine, SyncSchedule
from backend.src.models.sync_jobs import SyncJob, SyncJobStatus, SyncTriggerType
from backend.src.models.rbac import (
    Category,
    CategoryAssignment,
    EntityType,
    PermissionAction,
    PermissionEffect,
    PermissionRule,
)
from backend.src.schemas.connections import (
    BatchScheduleRequest,
    BatchScheduleResponse,
    ConnectionAssignmentResponse,
    ConnectionCreateRequest,
    ConnectionResponse,
    ConnectionTestResponse,
    ConnectionUpdateRequest,
    DiscoverDatabasesRequest,
    DiscoverDatabasesResponse,
    SyncScheduleResponse,
    UpdateConnectionAssignmentRequest,
    SyncScheduleUpdateRequest,
    TestUnsavedConnectionRequest,
)
from backend.src.schemas.sync_jobs import (
    CircuitBreakerStatusResponse,
    ConnectionDiagnosticTestResponse,
    SyncJobListResponse,
    SyncJobResponse,
)
from backend.src.core.celery_app import (
    QUEUE_PRIORITY,
    has_active_celery_worker,
    is_broker_available,
)
from backend.src.services.workers.circuit_breaker import circuit_breaker_manager
from backend.src.services.workers.tasks import (
    execute_metadata_sync,
    manual_metadata_sync_task,
    test_connection_sync,
)
from backend.src.services.audit.audit_service import record_audit_event
from backend.src.services.connections.connection_service import connection_service
from backend.src.services.connections.cron_validator import validate_cron_expression
from backend.src.services.scheduler.dynamic_beat import DatabaseScheduler
from backend.src.services.connectors.registry import default_connector_registry
from backend.src.services.connectors.postgres import PostgresConnector

logger = logging.getLogger(__name__)


def sanitize_uri_credentials(text: str) -> str:
    """
    Sanitizes URI credentials pattern (://user:pass@) to prevent leaking credentials/passwords.
    Replaces password with '***' (e.g. mongodb://user:pass@host -> mongodb://user:***@host).
    """
    if not text:
        return ""
    return re.sub(r"://([^:@/\s]*):([^/\s]+)@", r"://\1:***@", str(text))


def format_connection_error_persian(raw_error: str, context: str = "discovery") -> str:
    """
    Translates raw database connection/discovery error messages into clear, actionable Persian.
    Provides helpful hints to verify host/port/credentials or use «تست اتصال».
    Sanitizes any URI credentials pattern (://user:pass@) before returning error messages so passwords in MongoDB/SQL URIs are never leaked in error responses.
    """
    sanitized_error = sanitize_uri_credentials(raw_error or "")
    err_lower = sanitized_error.lower()

    # Missing Driver / Package
    if any(
        k in err_lower
        for k in [
            "missingdrivererror",
            "aioodbc",
            "pymssql",
            "aiomysql",
            "asyncmy",
            "oracledb",
            "motor",
            "pymongo",
            "clickhouse-connect",
            "clickhouse_connect",
            "no module named",
            "driver not found",
            "cannot import name",
        ]
    ) or ("نصب" in sanitized_error and ("درایور" in sanitized_error or "پکیج" in sanitized_error)):
        if any("\u0600" <= c <= "\u06FF" for c in sanitized_error) and ("نصب" in sanitized_error or "پکیج" in sanitized_error):
            return sanitized_error
        pkg = "مربوطه"
        if "aioodbc" in err_lower or "pymssql" in err_lower or "mssql" in err_lower:
            pkg = "'aioodbc' یا 'pymssql'"
        elif "aiomysql" in err_lower or "asyncmy" in err_lower or "mysql" in err_lower:
            pkg = "'aiomysql' یا 'asyncmy'"
        elif "oracledb" in err_lower or "oracle" in err_lower:
            pkg = "'oracledb'"
        elif "motor" in err_lower or "pymongo" in err_lower or "mongo" in err_lower:
            pkg = "'motor' یا 'pymongo'"
        elif "clickhouse" in err_lower:
            pkg = "'clickhouse-connect'"
        return f"درایور ارتباطی پایگاه داده بر روی سرور نصب نیست: لطفاً پکیج {pkg} را نصب نمایید."

    # Network / Timeout
    if any(k in err_lower for k in ["timeout", "timed out", "time out"]):
        if context == "discovery":
            return (
                "مهلت زمانی شناسایی پایگاه‌های داده به پایان رسید: سرور در مدت ۵ ثانیه پاسخ نداد. "
                "لطفاً آدرس سرور (هاست) و پورت را بررسی کرده یا از دکمه «تست اتصال» در پایین فرم استفاده کنید."
            )
        return (
            "مهلت زمانی اتصال به پایان رسید: سرور در مدت ۵ ثانیه پاسخ نداد. "
            "لطفاً آدرس سرور (هاست)، پورت و وضعیت ارتباط شبکه را بررسی نموده یا مجدداً از «تست اتصال» استفاده کنید."
        )

    # Authentication / Credentials
    if any(
        k in err_lower
        for k in [
            "password authentication failed",
            "authentication failed",
            "access denied",
            "credential",
            "auth_valid",
            "invalid username or password",
            "wrong_password",
            "login failed",
        ]
    ):
        if context == "discovery":
            return (
                "خطا در احراز هویت: نام کاربری یا رمز عبور نامعتبر است. "
                "لطفاً مشخصات کاربری را بررسی کرده یا از دکمه «تست اتصال» در پایین فرم استفاده کنید."
            )
        return (
            "خطا در احراز هویت: نام کاربری یا رمز عبور وارد شده نادرست است. "
            "لطفاً نام کاربری و رمز عبور را بررسی کرده و مجدداً از دکمه «تست اتصال» استفاده نمایید."
        )

    # Refused Connection
    if any(
        k in err_lower
        for k in [
            "connection refused",
            "refused",
            "could not connect to server",
            "10061",
            "errno 111",
            "errno 61",
            "actively refused",
        ]
    ):
        if context == "discovery":
            return (
                "ارتباط با سرور برقرار نشد: اتصال از سوی سرور مقصد رد شد (Connection Refused). "
                "لطفاً بررسی کنید سرویس دیتابیس در پورت مشخص‌شده فعال باشد یا از «تست اتصال» استفاده کنید."
            )
        return (
            "ارتباط با سرور برقرار نشد: اتصال از سوی سرور مقصد رد شد (Connection Refused). "
            "لطفاً بررسی کنید سرویس دیتابیس روی هاست و پورت تعیین‌شده در حال اجرا باشد یا از «تست اتصال» استفاده نمایید."
        )

    # Host unreachable / DNS / Network
    if any(
        k in err_lower
        for k in [
            "getaddrinfo failed",
            "name or service not known",
            "no route to host",
            "network is unreachable",
            "network unreachable",
            "host unreachable",
            "network error",
        ]
    ):
        if context == "discovery":
            return (
                "آدرس سرور (هاست) یافت نشد یا شبکه در دسترس نیست. "
                "لطفاً آدرس سرور و اتصال شبکه را بررسی نموده یا از دکمه «تست اتصال» استفاده کنید."
            )
        return (
            "آدرس سرور (هاست) یافت نشد یا ارتباط شبکه برقرار نیست. "
            "لطفاً آدرس هاست و اتصال شبکه را بررسی کرده و مجدداً «تست اتصال» را امتحان کنید."
        )

    # Database does not exist
    if any(k in err_lower for k in ["does not exist", "database not found"]):
        return (
            "پایگاه‌داده مشخص‌شده بر روی این سرور یافت نشد. "
            "لطفاً نام دیتابیس را بررسی کرده و از دکمه «تست اتصال» در پایین فرم استفاده کنید."
        )

    # Unsupported Engine
    if any(k in err_lower for k in ["not yet supported", "unsupported", "not supported"]):
        return (
            "شناسایی خودکار پایگاه‌داده برای این موتور در حال حاضر پشتیبانی نمی‌شود. "
            "لطفاً نام دیتابیس را به صورت دستی وارد کرده و از «تست اتصال» استفاده نمایید."
        )

    # Fallback Persian
    if context == "discovery":
        return (
            "خطا در شناسایی پایگاه‌های داده: امکان اتصال به سرور وجود ندارد. "
            "لطفاً آدرس سرور، پورت و مشخصات کاربری را بررسی کرده یا از دکمه «تست اتصال» در پایین فرم استفاده نمایید."
        )
    return (
        "خطا در برقراری اتصال به پایگاه‌داده. "
        "لطفاً آدرس سرور، پورت و مشخصات کاربری را بررسی کرده و مجدداً از دکمه «تست اتصال» استفاده کنید."
    )


def _validate_target_host(host: str) -> None:
    validate_target_host(host)


async def require_manage_schedules(
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> UserContext:
    if user_ctx.is_superadmin:
        return user_ctx
    deny_stmt = (
        select(1)
        .where(
            user_rule_matches(user_ctx),
            PermissionRule.action.in_([
                PermissionAction.MANAGE_SCHEDULES,
                PermissionAction.MANAGE_CONNECTIONS,
            ]),
            PermissionRule.effect == PermissionEffect.DENY,
        )
        .limit(1)
    )
    if (await db.execute(deny_stmt)).scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: Access to manage schedules is explicitly denied.",
        )
    allow_stmt = (
        select(1)
        .where(
            user_rule_matches(user_ctx),
            PermissionRule.action.in_([
                PermissionAction.MANAGE_SCHEDULES,
                PermissionAction.MANAGE_CONNECTIONS,
            ]),
            PermissionRule.effect == PermissionEffect.ALLOW,
        )
        .limit(1)
    )
    if (await db.execute(allow_stmt)).scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: User lacks MANAGE_SCHEDULES permission.",
        )
    return user_ctx


router = APIRouter(prefix="/connections", tags=["Connections"])


@router.post(
    "",
    response_model=ConnectionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new database connection profile",
)
async def create_connection(
    payload: ConnectionCreateRequest,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_CONNECTIONS)),
    db: AsyncSession = Depends(get_db_session),
) -> ConnectionResponse:
    """
    Registers a new database connection profile.
    Encrypts credentials using AES-256-GCM envelope encryption with a unique DEK.
    Validates 5-part cron syntax and persists immutable audit trail.
    """
    validate_target_host(payload.host)
    try:
        connection = await connection_service.create_connection(
            session=db,
            request=payload,
            actor_username=user_ctx.user.username,
            actor_id=user_ctx.user.id,
        )
        return connection_service.serialize_response(connection)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"پایگاه‌داده‌ای با عنوان «{payload.name}» از قبل ثبت شده است. لطفاً از عنوان دیگری استفاده کنید.",
        ) from exc


@router.get(
    "",
    response_model=List[ConnectionResponse],
    summary="List registered database connections",
)
async def list_connections(
    is_active: Optional[bool] = Query(None, description="Filter by active status"),
    search: Optional[str] = Query(None, description="Search by name, database, host, or owner"),
    engine_type: Optional[DatabaseEngine] = Query(None, description="Filter by engine type"),
    host: Optional[str] = Query(None, description="Filter by host/IP"),
    owner: Optional[str] = Query(None, description="Filter by owner"),
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> List[ConnectionResponse]:
    """
    Returns registered database connection profiles with masked credentials and optional search/filter criteria.
    """
    connections = await connection_service.list_connections(
        session=db,
        is_active=is_active,
        search=search,
        engine_type=engine_type,
        host=host,
        owner=owner,
    )
    return [connection_service.serialize_response(c) for c in connections]


@router.post(
    "/discover-databases",
    response_model=DiscoverDatabasesResponse,
    summary="Auto-discover non-template databases from host",
)
async def discover_databases(
    payload: DiscoverDatabasesRequest,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_CONNECTIONS)),
) -> DiscoverDatabasesResponse:
    """
    Connects transiently (NullPool, READ ONLY, 5s timeout) to the maintenance DB
    and queries pg_database (for PostgreSQL) returning list of active non-template databases.
    """
    _validate_target_host(payload.host)

    config = {
        "host": payload.host,
        "port": payload.port,
        "username": payload.credentials.get("username", ""),
        "password": payload.credentials.get("password", ""),
        "custom_params": payload.custom_params or {},
    }

    try:
        connector_cls = default_connector_registry.get_connector_class(payload.engine_type)
        result = await connector_cls.discover_databases_from_config(config)
        if result.get("success"):
            db_count = len(result.get("databases", []))
            persian_msg = f"شناسایی پایگاه‌های داده با موفقیت انجام شد ({db_count} پایگاه‌داده یافت شد)."
        else:
            persian_msg = format_connection_error_persian(result.get("message", ""), context="discovery")
        return DiscoverDatabasesResponse(
            success=result["success"],
            databases=result["databases"],
            latency_ms=result["latency_ms"],
            server_version=result.get("server_version"),
            message=persian_msg,
        )
    except NotImplementedError:
        return DiscoverDatabasesResponse(
            success=False,
            databases=[],
            latency_ms=0.0,
            server_version=None,
            message=(
                f"شناسایی خودکار پایگاه‌داده برای موتور «{payload.engine_type}» در حال حاضر پشتیبانی نمی‌شود. "
                "لطفاً نام دیتابیس را به صورت دستی وارد کرده و از «تست اتصال» استفاده نمایید."
            ),
        )
    except Exception as exc:
        logger.warning("Database discovery failed for %s:%s: %s", payload.host, payload.port, exc)
        return DiscoverDatabasesResponse(
            success=False,
            databases=[],
            latency_ms=0.0,
            server_version=None,
            message=format_connection_error_persian(str(exc), context="discovery"),
        )


@router.post(
    "/test-unsaved",
    response_model=ConnectionDiagnosticTestResponse,
    summary="Execute live dialect connection diagnostic test before saving",
)
async def test_unsaved_connection(
    payload: TestUnsavedConnectionRequest,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_CONNECTIONS)),
) -> ConnectionDiagnosticTestResponse:
    """
    Executes a transient 5-point dialect connectivity test bounded by a strict 5.0s timeout
    on unsaved connection credentials before persisting the connection profile.
    """
    _validate_target_host(payload.host)

    config = {
        "host": payload.host,
        "port": payload.port,
        "database_name": payload.database_name,
        "database": payload.database_name,
        "username": payload.credentials.get("username", ""),
        "password": payload.credentials.get("password", ""),
        "custom_params": payload.custom_params or {},
    }

    try:
        connector = default_connector_registry.create_connector(payload.engine_type, config)
        async with connector:
            test_res = await connector.test_connection()

        if test_res.success:
            msg = "اتصال به پایگاه‌داده با موفقیت برقرار شد."
        else:
            msg = format_connection_error_persian(test_res.message or "", context="test")

        return ConnectionDiagnosticTestResponse(
            success=test_res.success,
            latency_ms=test_res.latency_ms,
            dialect=test_res.dialect,
            server_version=test_res.server_version,
            message=msg,
            diagnostic_details=test_res.diagnostic_details,
            tested_at=test_res.tested_at,
        )
    except Exception as exc:
        sanitized_exc = sanitize_uri_credentials(str(exc))
        logger.warning("Unsaved connection test failed for %s:%s: %s", payload.host, payload.port, sanitized_exc)
        return ConnectionDiagnosticTestResponse(
            success=False,
            latency_ms=0.0,
            dialect=str(payload.engine_type.value if hasattr(payload.engine_type, "value") else payload.engine_type),
            server_version=None,
            message=format_connection_error_persian(str(exc), context="test"),
            diagnostic_details={"error": sanitized_exc},
            tested_at=datetime.now(timezone.utc),
        )


@router.get(
    "/{connection_id}",
    response_model=ConnectionResponse,
    summary="Get connection details by ID",
)
async def get_connection(
    connection_id: uuid.UUID,
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> ConnectionResponse:
    """
    Retrieves a single connection profile by UUID with masked credentials.
    """
    connection = await connection_service.get_connection(session=db, connection_id=connection_id)
    if connection is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Connection '{connection_id}' not found.",
        )
    return connection_service.serialize_response(connection)


@router.put(
    "/{connection_id}",
    response_model=ConnectionResponse,
    summary="Update connection profile and sync schedule",
)
async def update_connection(
    connection_id: uuid.UUID,
    payload: ConnectionUpdateRequest,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_CONNECTIONS)),
    db: AsyncSession = Depends(get_db_session),
) -> ConnectionResponse:
    """
    Updates connection profile attributes and schedule.
    Allows optional credentials on update so editing host/cron does not require re-typing passwords.
    """
    stmt = (
        select(DatabaseConnection)
        .options(selectinload(DatabaseConnection.sync_schedule))
        .where(DatabaseConnection.id == connection_id)
    )
    res = await db.execute(stmt)
    conn = res.scalar_one_or_none()
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Connection '{connection_id}' not found.",
        )

    if payload.name is not None:
        conn.name = payload.name
    if payload.engine_type is not None:
        conn.engine_type = payload.engine_type
    if payload.host is not None:
        validate_target_host(payload.host)
        conn.host = payload.host
    if payload.port is not None:
        conn.port = payload.port
    if payload.database_name is not None:
        conn.database_name = payload.database_name
    if payload.default_schema is not None:
        conn.default_schema = payload.default_schema
    if payload.owner is not None:
        conn.owner = payload.owner
    if payload.custom_params is not None:
        conn.custom_params = payload.custom_params
    if payload.is_active is not None:
        conn.is_active = payload.is_active

    # If new credentials provided, re-encrypt
    if payload.credentials:
        enc_dek, enc_creds = connection_service.crypto.encrypt_credentials(payload.credentials)
        conn.encrypted_dek = enc_dek
        conn.encrypted_credentials = enc_creds

    # Update SyncSchedule if cron_expression is provided
    if payload.cron_expression is not None:
        cron_expr = payload.cron_expression.strip()
        if cron_expr:
            validate_cron_expression(cron_expr)
            if conn.sync_schedule:
                conn.sync_schedule.cron_expression = cron_expr
                conn.sync_schedule.is_enabled = True
            else:
                sched = SyncSchedule(
                    id=uuid.uuid4(),
                    connection_id=conn.id,
                    cron_expression=cron_expr,
                    is_enabled=True,
                )
                db.add(sched)
                conn.sync_schedule = sched
        else:
            if conn.sync_schedule:
                conn.sync_schedule.is_enabled = False

    # Update category assignment if provided in payload
    if payload.category_id is not None:
        cat = await db.get(Category, payload.category_id)
        if not cat:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="دسته‌بندی / موضوع انتخاب‌شده یافت نشد.",
            )
        child_count_stmt = select(func.count(Category.id)).where(Category.parent_id == payload.category_id)
        child_count = (await db.execute(child_count_stmt)).scalar() or 0
        if child_count > 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="فقط برگ‌های درخت موضوعات (دسته‌بندی‌های بدون زیرمجموعه) قابل انتساب به پایگاه‌داده هستند.",
            )
        # Remove existing assignment
        await db.execute(
            delete(CategoryAssignment).where(
                (CategoryAssignment.entity_id == conn.id)
                & (CategoryAssignment.entity_type == EntityType.DATABASE)
            )
        )
        new_assign = CategoryAssignment(
            id=uuid.uuid4(),
            category_id=payload.category_id,
            entity_type=EntityType.DATABASE,
            entity_id=conn.id,
        )
        db.add(new_assign)
        conn._category_id = payload.category_id
        conn._category_name = cat.name
    else:
        # Check existing assignment
        assign_stmt = (
            select(CategoryAssignment.category_id, Category.name)
            .join(Category, Category.id == CategoryAssignment.category_id)
            .where(
                (CategoryAssignment.entity_id == conn.id)
                & (CategoryAssignment.entity_type == EntityType.DATABASE)
            )
        )
        existing_assign = (await db.execute(assign_stmt)).first()
        if existing_assign:
            conn._category_id, conn._category_name = existing_assign[0], existing_assign[1]
        else:
            conn._category_id, conn._category_name = None, None

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user.id,
        action="UPDATE_CONNECTION",
        entity_type=EntityType.DATABASE,
        entity_id=conn.id,
        diff_jsonb={"name": conn.name, "host": conn.host, "database": conn.database_name},
        flush=True,
    )
    await db.flush()

    refreshed = await connection_service.get_connection(db, conn.id)
    return connection_service.serialize_response(refreshed if refreshed is not None else conn)


@router.delete(
    "/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete connection profile",
)
async def delete_connection(
    connection_id: uuid.UUID,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_CONNECTIONS)),
    db: AsyncSession = Depends(get_db_session),
) -> None:
    conn = await db.get(DatabaseConnection, connection_id)
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Connection '{connection_id}' not found.",
        )

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user.id,
        action="DELETE_CONNECTION",
        entity_type=EntityType.DATABASE,
        entity_id=conn.id,
        diff_jsonb={"deleted_connection": conn.name},
        flush=True,
    )
    await db.execute(
        delete(CategoryAssignment).where(
            (CategoryAssignment.entity_id == conn.id)
            & (CategoryAssignment.entity_type == EntityType.DATABASE)
        )
    )
    await db.delete(conn)
    await db.flush()


@router.post(
    "/{connection_id}/test",
    response_model=ConnectionDiagnosticTestResponse,
    summary="Execute live dialect connection ping and diagnostic test",
)
async def test_connection_ping(
    connection_id: uuid.UUID,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_CONNECTIONS)),
    db: AsyncSession = Depends(get_db_session),
) -> ConnectionDiagnosticTestResponse:
    """
    Executes a transient dialect connectivity test bounded by a strict 5.0s timeout.
    Returns structured latency, reachability, and diagnostic error payload.
    Credentials decrypted strictly in memory. Resets circuit breaker on success.
    """
    conn = await db.get(DatabaseConnection, connection_id)
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Connection '{connection_id}' not found.",
        )

    validate_target_host(conn.host)
    result = await test_connection_sync(connection_id=connection_id, session=db)
    if result.get("success"):
        await circuit_breaker_manager.reset_circuit_breaker(session=db, connection_id=connection_id)

    tested_at_val = result.get("tested_at")
    if isinstance(tested_at_val, str):
        tested_at_dt = datetime.fromisoformat(tested_at_val)
    elif isinstance(tested_at_val, datetime):
        tested_at_dt = tested_at_val
    else:
        tested_at_dt = datetime.now(timezone.utc)

    msg = str(result.get("message", ""))
    if not result.get("success") and msg:
        msg = format_connection_error_persian(msg, context="test")

    return ConnectionDiagnosticTestResponse(
        success=bool(result.get("success")),
        latency_ms=float(result.get("latency_ms", 0.0)),
        dialect=str(result.get("dialect", "POSTGRESQL")),
        server_version=result.get("server_version"),
        message=msg,
        diagnostic_details=result.get("diagnostic_details"),
        tested_at=tested_at_dt,
    )


@router.get(
    "/{connection_id}/schedule",
    response_model=SyncScheduleResponse,
    summary="Get sync schedule for a connection",
)
async def get_connection_schedule(
    connection_id: uuid.UUID,
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> SyncScheduleResponse:
    conn = await db.get(DatabaseConnection, connection_id)
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Connection '{connection_id}' not found.")

    stmt = select(SyncSchedule).where(SyncSchedule.connection_id == connection_id)
    schedule = (await db.execute(stmt)).scalar_one_or_none()
    if schedule is None:
        # Create default schedule if none exists
        schedule = SyncSchedule(
            id=uuid.uuid4(),
            connection_id=connection_id,
            cron_expression="0 2 * * *",
            is_enabled=True,
        )
        db.add(schedule)
        await db.flush()

    await db.refresh(schedule)
    return SyncScheduleResponse.model_validate(schedule)


@router.put(
    "/{connection_id}/schedule",
    response_model=SyncScheduleResponse,
    summary="Update sync schedule for a connection",
)
async def update_connection_schedule(
    connection_id: uuid.UUID,
    payload: SyncScheduleUpdateRequest,
    user_ctx: UserContext = Depends(require_manage_schedules),
    db: AsyncSession = Depends(get_db_session),
) -> SyncScheduleResponse:
    conn = await db.get(DatabaseConnection, connection_id)
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Connection '{connection_id}' not found.")

    cron_expr = payload.cron_expression.strip()
    try:
        validate_cron_expression(cron_expr)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc) or "Invalid 5-part cron expression.",
        ) from exc

    now_utc = datetime.now(timezone.utc)
    next_run = (
        DatabaseScheduler.calculate_next_run(cron_expr, connection_id, now_utc)
        if payload.is_enabled
        else None
    )

    stmt = select(SyncSchedule).where(SyncSchedule.connection_id == connection_id)
    schedule = (await db.execute(stmt)).scalar_one_or_none()
    if schedule is None:
        schedule = SyncSchedule(
            id=uuid.uuid4(),
            connection_id=connection_id,
            cron_expression=cron_expr,
            is_enabled=payload.is_enabled,
            next_run_at=next_run,
        )
        db.add(schedule)
    else:
        schedule.cron_expression = cron_expr
        schedule.is_enabled = payload.is_enabled
        schedule.next_run_at = next_run

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user_id,
        action="SCHEDULE_UPDATED",
        entity_type=EntityType.DATABASE,
        entity_id=connection_id,
        diff_jsonb={"cron_expression": payload.cron_expression, "is_enabled": payload.is_enabled},
        flush=True,
    )
    await db.flush()
    await db.refresh(schedule)

    return SyncScheduleResponse.model_validate(schedule)


@router.post(
    "/{connection_id}/sync",
    response_model=SyncJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger immediate synchronization of database metadata",
)
async def trigger_connection_sync(
    connection_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    user_ctx: UserContext = Depends(require_manage_schedules),
    db: AsyncSession = Depends(get_db_session),
) -> SyncJobResponse:
    conn = await db.get(DatabaseConnection, connection_id)
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Connection '{connection_id}' not found.")

    validate_target_host(conn.host)

    # Concurrency guard: 409 Conflict if active sync is already queued or running
    active_stmt = select(SyncJob).where(
        SyncJob.connection_id == connection_id,
        SyncJob.status.in_([SyncJobStatus.QUEUED.value, SyncJobStatus.RUNNING.value]),
    )
    active_job = (await db.execute(active_stmt)).scalar_one_or_none()
    if active_job is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A sync job is already queued or running for connection '{conn.name}'.",
        )

    worker_available = has_active_celery_worker()
    is_prod = (settings.ENVIRONMENT or "").strip().lower() in ("production", "prod")
    if not worker_available and is_prod:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="سرویس پردازش پس‌زمینه (Celery) در دسترس نیست.",
        )

    stmt = select(SyncSchedule).where(SyncSchedule.connection_id == connection_id)
    schedule = (await db.execute(stmt)).scalar_one_or_none()

    job = SyncJob(
        id=uuid.uuid4(),
        connection_id=connection_id,
        schedule_id=schedule.id if schedule else None,
        status=SyncJobStatus.QUEUED.value,
        triggered_by=SyncTriggerType.MANUAL.value,
        priority=10,
    )
    db.add(job)
    await db.flush()

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user_id,
        action="TRIGGER_MANUAL_SYNC",
        entity_type=EntityType.DATABASE,
        entity_id=connection_id,
        diff_jsonb={"job_id": str(job.id), "status": SyncJobStatus.QUEUED.value},
        flush=True,
    )
    # Commit transaction BEFORE dispatching so the SyncJob row is 100% committed
    # and immediately visible to concurrent worker/in-process background tasks.
    await db.commit()
    await db.refresh(job)

    if worker_available:
        try:
            manual_metadata_sync_task.apply_async(
                args=[str(connection_id), str(job.id)],
                queue=QUEUE_PRIORITY,
                priority=9,
                retry=False,
            )
            return SyncJobResponse.model_validate(job)
        except Exception as exc:
            logger.error("Failed to dispatch Celery sync task for connection %s: %s", connection_id, exc)
            if is_prod:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="سرویس پردازش پس‌زمینه (Celery) در دسترس نیست.",
                ) from exc

    logger.info("Celery worker unavailable in non-production mode; running manual sync %s via FastAPI BackgroundTasks.", job.id)
    background_tasks.add_task(execute_metadata_sync, str(connection_id), str(job.id))

    return SyncJobResponse.model_validate(job)


@router.post(
    "/{connection_id}/circuit-breaker/reset",
    response_model=CircuitBreakerStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Reset tripped circuit breaker",
)
async def reset_circuit_breaker(
    connection_id: uuid.UUID,
    user_ctx: UserContext = Depends(require_manage_schedules),
    db: AsyncSession = Depends(get_db_session),
) -> CircuitBreakerStatusResponse:
    conn = await db.get(DatabaseConnection, connection_id)
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Connection '{connection_id}' not found.")

    schedule = await circuit_breaker_manager.reset_circuit_breaker(session=db, connection_id=connection_id)
    if schedule is None:
        schedule = SyncSchedule(
            id=uuid.uuid4(),
            connection_id=connection_id,
            cron_expression="0 2 * * *",
            is_enabled=True,
            circuit_state="CLOSED",
            consecutive_failures=0,
        )
        db.add(schedule)
        await db.flush()
        await db.refresh(schedule)

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user_id,
        action="RESET_CIRCUIT_BREAKER",
        entity_type=EntityType.DATABASE,
        entity_id=connection_id,
        diff_jsonb={"circuit_state": "CLOSED", "consecutive_failures": 0},
        flush=True,
    )
    await db.flush()

    return CircuitBreakerStatusResponse(
        connection_id=connection_id,
        circuit_state=schedule.circuit_state,
        consecutive_failures=schedule.consecutive_failures,
        cooldown_until=schedule.cooldown_until,
    )


from backend.src.api.v1.sync_jobs import decode_sync_cursor, encode_sync_cursor


@router.get(
    "/{connection_id}/jobs",
    response_model=SyncJobListResponse,
    summary="List execution history for a connection",
)
async def list_connection_sync_jobs(
    connection_id: uuid.UUID,
    limit: int = Query(20, ge=1, le=100, description="Items limit"),
    cursor: Optional[str] = Query(None, description="Keyset cursor token"),
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> SyncJobListResponse:
    conn = await db.get(DatabaseConnection, connection_id)
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Connection '{connection_id}' not found.",
        )

    count_stmt = select(func.count(SyncJob.id)).where(SyncJob.connection_id == connection_id)
    total_res = await db.execute(count_stmt)
    total = total_res.scalar() or 0

    query = (
        select(SyncJob)
        .where(SyncJob.connection_id == connection_id)
        .order_by(SyncJob.created_at.desc(), SyncJob.id.desc())
    )

    if cursor:
        try:
            cursor_dt, cursor_id = decode_sync_cursor(cursor)
            query = query.where(
                or_(
                    SyncJob.created_at < cursor_dt,
                    (SyncJob.created_at == cursor_dt) & (SyncJob.id < cursor_id),
                )
            )
        except Exception:
            logger.warning("Invalid cursor token provided: %s", cursor)

    query = query.limit(limit + 1)
    res = await db.execute(query)
    rows = list(res.scalars().all())

    next_cursor = None
    if len(rows) > limit:
        next_item = rows[limit - 1]
        next_cursor = encode_sync_cursor(next_item.created_at, next_item.id)
        rows = rows[:limit]

    items = [SyncJobResponse.model_validate(row) for row in rows]
    return SyncJobListResponse(items=items, total=total, next_cursor=next_cursor)


@router.post(
    "/batch-schedule",
    response_model=BatchScheduleResponse,
    status_code=status.HTTP_200_OK,
    summary="Batch create or update sync schedules for multiple connections",
)
async def batch_update_schedules(
    payload: BatchScheduleRequest,
    user_ctx: UserContext = Depends(require_manage_schedules),
    db: AsyncSession = Depends(get_db_session),
) -> BatchScheduleResponse:
    """
    Validates a 5-part cron expression, atomically creates or updates SyncSchedule
    for all selected connections, and records an audit log event.
    """
    cron_expr = payload.cron_expression.strip()
    try:
        validate_cron_expression(cron_expr)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc) or "Invalid 5-part cron expression.",
        ) from exc

    unique_ids = list(dict.fromkeys(payload.connection_ids))
    conn_stmt = select(DatabaseConnection).where(DatabaseConnection.id.in_(unique_ids))
    conns = list((await db.execute(conn_stmt)).scalars().all())
    if not conns:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="None of the specified connections were found.",
        )

    found_ids = [c.id for c in conns]
    sched_stmt = select(SyncSchedule).where(SyncSchedule.connection_id.in_(found_ids))
    existing_schedules = {
        s.connection_id: s for s in (await db.execute(sched_stmt)).scalars().all()
    }

    now_utc = datetime.now(timezone.utc)
    updated_schedules: List[SyncSchedule] = []
    for cid in found_ids:
        next_run = (
            DatabaseScheduler.calculate_next_run(cron_expr, cid, now_utc)
            if payload.is_enabled
            else None
        )
        sched = existing_schedules.get(cid)
        if sched is None:
            sched = SyncSchedule(
                id=uuid.uuid4(),
                connection_id=cid,
                cron_expression=cron_expr,
                is_enabled=payload.is_enabled,
                next_run_at=next_run,
                circuit_state="CLOSED",
                consecutive_failures=0,
            )
            db.add(sched)
        else:
            sched.cron_expression = cron_expr
            sched.is_enabled = payload.is_enabled
            sched.next_run_at = next_run
        updated_schedules.append(sched)

    await db.flush()
    for sched in updated_schedules:
        await db.refresh(sched)

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user_id,
        action="BATCH_UPDATE_SYNC_SCHEDULE",
        entity_type=EntityType.DATABASE,
        entity_id=found_ids[0],
        diff_jsonb={
            "connection_ids": [str(cid) for cid in found_ids],
            "cron_expression": cron_expr,
            "is_enabled": payload.is_enabled,
            "updated_count": len(updated_schedules),
        },
        flush=True,
    )
    await db.commit()

    return BatchScheduleResponse(
        updated_count=len(updated_schedules),
        cron_expression=cron_expr,
        is_enabled=payload.is_enabled,
        schedules=[SyncScheduleResponse.model_validate(s) for s in updated_schedules],
    )


@router.patch(
    "/{connection_id}/assignment",
    response_model=ConnectionAssignmentResponse,
    summary="Assign, update, or clear the responsible expert for a database connection",
)
async def update_connection_assignment(
    connection_id: uuid.UUID,
    payload: UpdateConnectionAssignmentRequest,
    user_ctx: UserContext = Depends(require_permission(PermissionAction.MANAGE_DB_USERS)),
    db: AsyncSession = Depends(get_db_session),
) -> ConnectionAssignmentResponse:
    """Updates responsible expert governance metadata and emits an immutable AuditLog event."""
    from backend.src.models.identity import User

    conn = await db.get(DatabaseConnection, connection_id)
    if conn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"پایگاه داده با شناسه '{connection_id}' یافت نشد.",
        )

    old_snapshot = {
        "assigned_expert_id": str(conn.assigned_expert_id) if conn.assigned_expert_id else None,
        "assigned_expert_name": conn.assigned_expert_name,
        "assigned_at": conn.assigned_at.isoformat() if conn.assigned_at else None,
    }

    cleaned_name = payload.assigned_expert_name.strip() if payload.assigned_expert_name else None
    new_expert_id = payload.assigned_expert_id
    new_expert_name = cleaned_name
    new_assigned_at = payload.assigned_at

    if new_expert_id is not None:
        expert_user = await db.get(User, new_expert_id)
        if expert_user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="کاربر کارشناس انتخاب‌شده در سیستم یافت نشد.",
            )
        if not new_expert_name:
            new_expert_name = (expert_user.full_name or expert_user.username).strip()

    if new_expert_id is None and not new_expert_name:
        # Unassign clears all assignment fields together
        new_expert_id = None
        new_expert_name = None
        new_assigned_at = None
    elif new_assigned_at is None:
        new_assigned_at = datetime.now(timezone.utc)

    conn.assigned_expert_id = new_expert_id
    conn.assigned_expert_name = new_expert_name
    conn.assigned_at = new_assigned_at

    new_snapshot = {
        "assigned_expert_id": str(new_expert_id) if new_expert_id else None,
        "assigned_expert_name": new_expert_name,
        "assigned_at": new_assigned_at.isoformat() if new_assigned_at else None,
    }

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user_id,
        action="UPDATE_DB_EXPERT_ASSIGNMENT",
        entity_type=EntityType.DATABASE,
        entity_id=conn.id,
        diff_jsonb={"old": old_snapshot, "new": new_snapshot},
        flush=True,
    )
    await db.commit()
    await db.refresh(conn)

    return ConnectionAssignmentResponse(
        connection_id=conn.id,
        assigned_expert_id=conn.assigned_expert_id,
        assigned_expert_name=conn.assigned_expert_name,
        assigned_at=conn.assigned_at,
    )


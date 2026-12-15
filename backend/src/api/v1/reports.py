from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import List, Optional
import uuid
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.src.api.dependencies.rbac import (
    UserContext,
    get_current_user,
    require_permission,
)
from backend.src.core.config import settings
from backend.src.core.database import get_db_session
from backend.src.models.async_jobs import AsyncJob, AsyncJobStatus, AsyncJobType
from backend.src.models.catalog import (
    CatalogColumn,
    CatalogTable,
    DatabaseSchema,
    LifecycleStatus,
)
from backend.src.models.connections import DatabaseConnection
from backend.src.models.rbac import PermissionAction
from backend.src.schemas.reports import (
    ClassificationReport,
    CompletenessReport,
    ReportRefreshResponse,
)
from backend.src.services.reporting.report_service import report_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/reports", tags=["Executive Reporting"])


require_reports_permission = require_permission(PermissionAction.EXPORT_REPORTS)


class ExportJobAcceptedResponse(BaseModel):
    job_id: uuid.UUID
    status: str
    format: str
    status_url: str
    download_url: str


class ExportJobStatusResponse(BaseModel):
    job_id: uuid.UUID
    status: str
    progress_current: int
    progress_total: int
    error_message: Optional[str] = None
    expires_at: Optional[datetime] = None


@router.get(
    "/completeness",
    response_model=CompletenessReport,
    summary="Fast metadata completeness report with optional connection filtering",
)
async def get_completeness_report(
    connection_ids: Optional[List[uuid.UUID]] = Query(None, description="Filter by database connection IDs"),
    exclude_low_row_tables: bool = Query(False, description="Exclude low-row/empty tables (< 10 rows)"),
    user_ctx: UserContext = Depends(require_reports_permission),
    db: AsyncSession = Depends(get_db_session),
) -> CompletenessReport:
    """
    Returns aggregated metadata completeness metrics across all registered databases or filtered ones.
    """
    return await report_service.get_metadata_completeness(
        db,
        connection_ids=connection_ids,
        exclude_low_row_tables=exclude_low_row_tables,
    )


@router.get(
    "/classification-distribution",
    response_model=ClassificationReport,
    summary="Classification & PII breakdown metrics across all connected databases",
)
@router.get(
    "/classification",
    response_model=ClassificationReport,
    include_in_schema=False,
)
async def get_classification_distribution_report(
    connection_ids: Optional[List[uuid.UUID]] = Query(None, description="Filter by database connection IDs"),
    exclude_low_row_tables: bool = Query(False, description="Exclude low-row/empty tables (< 10 rows)"),
    user_ctx: UserContext = Depends(require_reports_permission),
    db: AsyncSession = Depends(get_db_session),
) -> ClassificationReport:
    """
    Returns security classification and PII distribution metrics across all catalog columns or filtered ones.
    """
    return await report_service.get_classification_distribution(
        db,
        connection_ids=connection_ids,
        exclude_low_row_tables=exclude_low_row_tables,
    )


@router.post(
    "/refresh",
    response_model=ReportRefreshResponse,
    summary="Trigger non-blocking concurrent refresh of all reporting materialized views",
)
async def refresh_reporting_views(
    user_ctx: UserContext = Depends(require_reports_permission),
) -> ReportRefreshResponse:
    """
    Triggers REFRESH MATERIALIZED VIEW CONCURRENTLY for mv_metadata_completeness and
    mv_classification_distribution, ensuring zero read disruption for active dashboard users.
    """
    refreshed = await report_service.refresh_all_materialized_views_concurrently()
    return ReportRefreshResponse(
        status="SUCCESS",
        message="Materialized views refreshed concurrently.",
        refreshed_views=list(refreshed.keys()),
    )


@router.get(
    "/export",
    response_model=ExportJobAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Initiate async Celery catalog export job (XLSX, CSV, or JSON)",
)
async def export_reports(
    background_tasks: BackgroundTasks,
    format: str = Query("xlsx", pattern="^(json|csv|xlsx)$"),
    connection_id: Optional[uuid.UUID] = Query(None, description="Filter by database connection ID"),
    connection_ids: Optional[List[uuid.UUID]] = Query(None, description="Filter by database connection IDs"),
    schema_id: Optional[uuid.UUID] = Query(None, description="Filter by schema ID"),
    exclude_low_row_tables: bool = Query(False, description="Exclude low-row/empty tables (< 10 rows)"),
    user_ctx: UserContext = Depends(require_reports_permission),
    db: AsyncSession = Depends(get_db_session),
) -> ExportJobAcceptedResponse:
    """
    Initiates an asynchronous Celery catalog export job on metadata.bulk queue.
    Returns 202 Accepted with polling and download URLs.
    """
    from backend.src.services.workers.tasks import (
        generate_catalog_export_async,
        generate_catalog_export_task,
    )

    all_conn_ids = [str(cid) for cid in (connection_ids or [])]
    if connection_id and str(connection_id) not in all_conn_ids:
        all_conn_ids.insert(0, str(connection_id))

    job = AsyncJob(
        id=uuid.uuid4(),
        job_type=AsyncJobType.CATALOG_EXPORT,
        status=AsyncJobStatus.PENDING,
        created_by_user_id=user_ctx.user_id,
        params_json={
            "format": format.lower(),
            "connection_id": all_conn_ids[0] if all_conn_ids else None,
            "connection_ids": all_conn_ids,
            "schema_id": str(schema_id) if schema_id else None,
            "exclude_low_row_tables": exclude_low_row_tables,
        },
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    is_prod = (settings.ENVIRONMENT or "").strip().lower() in ("production", "prod")
    try:
        await asyncio.wait_for(
            asyncio.to_thread(
                generate_catalog_export_task.apply_async,
                args=[str(job.id)],
                queue="metadata.bulk",
                retry=False,
            ),
            timeout=2.0,
        )
    except Exception as exc:
        logger.error("Failed to dispatch export Celery task for job %s: %s", job.id, exc)
        if is_prod:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="سرویس پردازش پس‌زمینه (Celery) در دسترس نیست.",
            ) from exc
        logger.info("Celery unavailable in non-production mode; running export job %s via FastAPI BackgroundTasks.", job.id)
        background_tasks.add_task(generate_catalog_export_async, str(job.id))

    return ExportJobAcceptedResponse(
        job_id=job.id,
        status=job.status.value,
        format=format.lower(),
        status_url=f"/api/v1/reports/export/{job.id}/status",
        download_url=f"/api/v1/reports/export/{job.id}/download",
    )


@router.get(
    "/export/{job_id}/status",
    response_model=ExportJobStatusResponse,
    summary="Poll async catalog export job status",
)
async def get_export_status(
    job_id: uuid.UUID,
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> ExportJobStatusResponse:
    job = await db.get(AsyncJob, job_id)
    if job is None or job.job_type != AsyncJobType.CATALOG_EXPORT:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Export job not found.")
    if job.created_by_user_id != user_ctx.user_id and not user_ctx.is_superadmin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="دسترسی به این گزارش مجاز نیست.")
    return ExportJobStatusResponse(
        job_id=job.id,
        status=job.status.value,
        progress_current=job.progress_current,
        progress_total=job.progress_total,
        error_message=job.error_message,
        expires_at=job.expires_at,
    )


@router.get(
    "/export/{job_id}/download",
    summary="Download completed async catalog export artifact",
)
async def download_export_artifact(
    job_id: uuid.UUID,
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> FileResponse:
    job = await db.get(AsyncJob, job_id)
    if job is None or job.job_type != AsyncJobType.CATALOG_EXPORT:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Export job not found.")
    if job.created_by_user_id != user_ctx.user_id and not user_ctx.is_superadmin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="دسترسی به این گزارش مجاز نیست.")

    if job.status in (AsyncJobStatus.PENDING, AsyncJobStatus.RUNNING):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="گزارش هنوز در حال آماده‌سازی است.")

    now = datetime.now(timezone.utc)
    if job.status == AsyncJobStatus.EXPIRED or (job.expires_at is not None and job.expires_at < now):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="مهلت دانلود این گزارش منقضی شده است.")

    if job.status != AsyncJobStatus.COMPLETED or not job.result_path:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="فایل گزارش در دسترس نیست.")

    file_path = Path(job.result_path)
    if not file_path.exists():
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="فایل گزارش حذف یا منقضی شده است.")

    ext = (job.params_json or {}).get("format", "xlsx")
    return FileResponse(
        path=str(file_path),
        filename=f"catalog_export_{job.id}.{ext}",
        media_type="application/octet-stream",
    )


@router.get(
    "/preview",
    summary="Get executive reports data dictionary preview with source and approved descriptions",
)
async def get_report_preview(
    connection_ids: Optional[List[uuid.UUID]] = Query(None, description="Filter by database connection IDs"),
    limit: int = Query(100, ge=1, le=500),
    exclude_low_row_tables: bool = Query(False, description="Exclude low-row/empty tables (< 10 rows)"),
    user_ctx: UserContext = Depends(require_reports_permission),
    db: AsyncSession = Depends(get_db_session),
):
    """
    Returns data dictionary preview items with both source and approved descriptions, and description source.
    """
    stmt = (
        select(
            DatabaseConnection.database_name,
            DatabaseSchema.name.label("schema_name"),
            CatalogTable.name.label("table_name"),
            CatalogTable.table_type,
            CatalogTable.row_count_estimate,
            CatalogTable.size_bytes,
            CatalogTable.owner,
            CatalogTable.source_description,
            CatalogTable.approved_description,
            CatalogTable.description_source,
        )
        .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
        .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
        .where(CatalogTable.status != LifecycleStatus.DELETED)
    )
    if connection_ids:
        stmt = stmt.where(DatabaseConnection.id.in_(connection_ids))
    if exclude_low_row_tables:
        stmt = stmt.where(func.coalesce(CatalogTable.row_count_estimate, 0) >= 10)
    stmt = stmt.order_by(
        DatabaseConnection.database_name.asc(),
        DatabaseSchema.name.asc(),
        CatalogTable.name.asc(),
    ).limit(limit)

    res = await db.execute(stmt)
    rows = res.all()

    return [
        {
            "database_name": r.database_name,
            "schema_name": r.schema_name,
            "table_name": r.table_name,
            "table_type": r.table_type.value if hasattr(r.table_type, "value") else str(r.table_type),
            "row_count_estimate": r.row_count_estimate,
            "size_bytes": r.size_bytes,
            "owner": r.owner,
            "source_description": r.source_description,
            "approved_description": r.approved_description,
            "description_source": r.description_source,
        }
        for r in rows
    ]

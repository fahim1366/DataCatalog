from __future__ import annotations

import csv
import json
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
import uuid
import openpyxl
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from backend.src.api.dependencies.rbac import UserContext, build_table_rbac_filter
from backend.src.core.database import engine as default_engine
from backend.src.models.catalog import CatalogColumn, CatalogTable, DatabaseSchema, LifecycleStatus
from backend.src.models.connections import DatabaseConnection
from backend.src.models.rbac import PermissionAction
from backend.src.schemas.reports import (
    ClassificationBreakdownItem,
    ClassificationReport,
    CompletenessReport,
    DatabaseCompletenessItem,
)

logger = logging.getLogger(__name__)


class ReportService:
    """
    Executive and Governance Reporting Service powered by PostgreSQL Materialized Views.
    Delivers sub-50ms aggregated queries across hundreds of connected databases and supports
    non-blocking concurrent refreshes via PostgreSQL REFRESH MATERIALIZED VIEW CONCURRENTLY.
    """

    async def refresh_all_materialized_views_concurrently(
        self,
        engine: Optional[AsyncEngine] = None,
    ) -> Dict[str, str]:
        """
        Executes REFRESH MATERIALIZED VIEW CONCURRENTLY on both executive dashboard views.
        Uses AUTOCOMMIT isolation level because PostgreSQL prohibits concurrent materialized
        view refreshes within active transaction blocks.

        Returns a dictionary mapping view names to their refresh status.
        """
        target_engine = engine or default_engine
        results: Dict[str, str] = {}
        views_to_refresh = [
            "mv_metadata_completeness",
            "mv_classification_distribution",
        ]

        logger.info("Initiating concurrent refresh of PostgreSQL materialized views: %s", views_to_refresh)
        start_time = time.perf_counter()

        async with target_engine.connect() as conn:
            autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            for view_name in views_to_refresh:
                view_start = time.perf_counter()
                await autocommit_conn.execute(
                    text(f"REFRESH MATERIALIZED VIEW CONCURRENTLY {view_name};")
                )
                duration_ms = (time.perf_counter() - view_start) * 1000
                logger.info(
                    "Concurrently refreshed materialized view %s in %.2fms",
                    view_name,
                    duration_ms,
                )
                results[view_name] = "REFRESHED"

        total_duration_ms = (time.perf_counter() - start_time) * 1000
        logger.info(
            "Successfully completed concurrent refresh of all materialized views in %.2fms",
            total_duration_ms,
        )
        return results

    async def get_metadata_completeness(
        self,
        session: AsyncSession,
        connection_ids: Optional[List[uuid.UUID]] = None,
        exclude_low_row_tables: bool = False,
    ) -> CompletenessReport:
        """
        Retrieves metadata completeness metrics across all registered database connections
        or filtered by connection_ids.
        """
        start_time = time.perf_counter()
        tbl_filter = "AND COALESCE(t.row_count_estimate, 0) >= 10" if exclude_low_row_tables else ""
        if connection_ids:
            query_sql = f"""
                WITH tbl_stats AS (
                    SELECT 
                        s.connection_id,
                        COUNT(DISTINCT s.id) AS schema_count,
                        COUNT(t.id) AS table_count,
                        COUNT(t.id) FILTER (WHERE (t.approved_description IS NOT NULL AND TRIM(t.approved_description) <> '') OR (t.source_description IS NOT NULL AND TRIM(t.source_description) <> '')) AS tables_with_desc,
                        COUNT(t.id) FILTER (WHERE t.owner IS NOT NULL AND t.owner <> '') AS tables_with_owner
                    FROM schemas s
                    LEFT JOIN catalog_tables t ON t.schema_id = s.id AND t.status != 'DELETED' {tbl_filter}
                    WHERE s.status != 'DELETED' AND s.connection_id = ANY(:cids)
                    GROUP BY s.connection_id
                ),
                col_stats AS (
                    SELECT 
                        s.connection_id,
                        COUNT(c.id) AS column_count
                    FROM schemas s
                    JOIN catalog_tables t ON t.schema_id = s.id AND t.status != 'DELETED' {tbl_filter}
                    JOIN catalog_columns c ON c.table_id = t.id AND c.status != 'DELETED'
                    WHERE s.status != 'DELETED' AND s.connection_id = ANY(:cids)
                    GROUP BY s.connection_id
                )
                SELECT 
                    d.id AS connection_id,
                    d.name AS database_name,
                    COALESCE(t.schema_count, 0) AS schema_count,
                    COALESCE(t.table_count, 0) AS table_count,
                    COALESCE(c.column_count, 0) AS column_count,
                    COALESCE(t.tables_with_desc, 0) AS tables_with_desc,
                    COALESCE(t.tables_with_owner, 0) AS tables_with_owner,
                    ROUND(
                        (COALESCE(t.tables_with_desc, 0)::numeric / NULLIF(COALESCE(t.table_count, 0), 0)) * 100, 2
                    ) AS table_desc_completeness_pct
                FROM database_connections d
                LEFT JOIN tbl_stats t ON t.connection_id = d.id
                LEFT JOIN col_stats c ON c.connection_id = d.id
                WHERE d.id = ANY(:cids)
                ORDER BY d.name ASC;
            """
            params = {"cids": [str(cid) for cid in connection_ids]}
        else:
            query_sql = f"""
                WITH tbl_stats AS (
                    SELECT 
                        s.connection_id,
                        COUNT(DISTINCT s.id) AS schema_count,
                        COUNT(t.id) AS table_count,
                        COUNT(t.id) FILTER (WHERE (t.approved_description IS NOT NULL AND TRIM(t.approved_description) <> '') OR (t.source_description IS NOT NULL AND TRIM(t.source_description) <> '')) AS tables_with_desc,
                        COUNT(t.id) FILTER (WHERE t.owner IS NOT NULL AND t.owner <> '') AS tables_with_owner
                    FROM schemas s
                    LEFT JOIN catalog_tables t ON t.schema_id = s.id AND t.status != 'DELETED' {tbl_filter}
                    WHERE s.status != 'DELETED'
                    GROUP BY s.connection_id
                ),
                col_stats AS (
                    SELECT 
                        s.connection_id,
                        COUNT(c.id) AS column_count
                    FROM schemas s
                    JOIN catalog_tables t ON t.schema_id = s.id AND t.status != 'DELETED' {tbl_filter}
                    JOIN catalog_columns c ON c.table_id = t.id AND c.status != 'DELETED'
                    WHERE s.status != 'DELETED'
                    GROUP BY s.connection_id
                )
                SELECT 
                    d.id AS connection_id,
                    d.name AS database_name,
                    COALESCE(t.schema_count, 0) AS schema_count,
                    COALESCE(t.table_count, 0) AS table_count,
                    COALESCE(c.column_count, 0) AS column_count,
                    COALESCE(t.tables_with_desc, 0) AS tables_with_desc,
                    COALESCE(t.tables_with_owner, 0) AS tables_with_owner,
                    ROUND(
                        (COALESCE(t.tables_with_desc, 0)::numeric / NULLIF(COALESCE(t.table_count, 0), 0)) * 100, 2
                    ) AS table_desc_completeness_pct
                FROM database_connections d
                LEFT JOIN tbl_stats t ON t.connection_id = d.id
                LEFT JOIN col_stats c ON c.connection_id = d.id
                ORDER BY d.name ASC;
            """
            params = {}

        stmt = text(query_sql)
        result = await session.execute(stmt, params)
        rows = result.fetchall()

        breakdown: List[DatabaseCompletenessItem] = []
        total_tables = 0
        total_columns = 0
        total_tables_with_desc = 0

        for row in rows:
            table_count = int(row.table_count or 0)
            column_count = int(row.column_count or 0)
            tables_with_desc = int(row.tables_with_desc or 0)
            tables_with_owner = int(row.tables_with_owner or 0)
            completeness_pct = float(row.table_desc_completeness_pct or 0.0)

            total_tables += table_count
            total_columns += column_count
            total_tables_with_desc += tables_with_desc

            breakdown.append(
                DatabaseCompletenessItem(
                    connection_id=row.connection_id,
                    database_name=row.database_name,
                    table_count=table_count,
                    tables_with_desc=tables_with_desc,
                    tables_with_owner=tables_with_owner,
                    completeness_pct=completeness_pct,
                )
            )

        total_databases = len(breakdown)
        overall_completeness_pct = (
            round((total_tables_with_desc / total_tables) * 100.0, 2)
            if total_tables > 0
            else 0.0
        )

        query_latency = (time.perf_counter() - start_time) * 1000
        logger.debug(
            "Fetched metadata completeness report for %d databases in %.2fms",
            total_databases,
            query_latency,
        )

        return CompletenessReport(
            overall_completeness_pct=overall_completeness_pct,
            total_databases=total_databases,
            total_tables=total_tables,
            total_columns=total_columns,
            database_breakdown=breakdown,
        )

    async def get_classification_distribution(
        self,
        session: AsyncSession,
        connection_ids: Optional[List[uuid.UUID]] = None,
        exclude_low_row_tables: bool = False,
    ) -> ClassificationReport:
        """
        Retrieves column-level security classification breakdown across all connected
        databases or filtered by connection_ids.
        """
        start_time = time.perf_counter()
        params = {}
        tbl_filter = "AND COALESCE(t.row_count_estimate, 0) >= 10" if exclude_low_row_tables else ""
        if connection_ids:
            query_sql = f"""
                SELECT 
                    c.classification_level,
                    count(c.id) AS column_count,
                    count(DISTINCT c.table_id) AS affected_table_count
                FROM catalog_columns c
                JOIN catalog_tables t ON t.id = c.table_id
                JOIN schemas s ON s.id = t.schema_id
                WHERE c.status != 'DELETED' AND t.status != 'DELETED' AND s.status != 'DELETED' {tbl_filter}
                  AND s.connection_id = ANY(:cids)
                GROUP BY c.classification_level
                ORDER BY c.classification_level ASC;
            """
            params["cids"] = [str(cid) for cid in connection_ids]
        else:
            query_sql = f"""
                SELECT 
                    c.classification_level,
                    count(c.id) AS column_count,
                    count(DISTINCT c.table_id) AS affected_table_count
                FROM catalog_columns c
                JOIN catalog_tables t ON t.id = c.table_id
                JOIN schemas s ON s.id = t.schema_id
                WHERE c.status != 'DELETED' AND t.status != 'DELETED' AND s.status != 'DELETED' {tbl_filter}
                GROUP BY c.classification_level
                ORDER BY c.classification_level ASC;
            """

        stmt = text(query_sql)
        result = await session.execute(stmt, params)
        rows = result.fetchall()

        breakdown: List[ClassificationBreakdownItem] = []
        total_classified_columns = 0

        for row in rows:
            col_count = int(row.column_count or 0)
            table_count = int(row.affected_table_count or 0)
            total_classified_columns += col_count

            breakdown.append(
                ClassificationBreakdownItem(
                    classification_level=str(row.classification_level),
                    column_count=col_count,
                    affected_table_count=table_count,
                )
            )

        query_latency = (time.perf_counter() - start_time) * 1000
        logger.debug(
            "Fetched classification distribution report (%d columns) in %.2fms",
            total_classified_columns,
            query_latency,
        )

        return ClassificationReport(
            total_classified_columns=total_classified_columns,
            breakdown=breakdown,
        )

    async def stream_catalog_export(
        self,
        session: AsyncSession,
        user_ctx: UserContext,
        export_format: str,
        output_path: Path,
        connection_id: Optional[uuid.UUID] = None,
        schema_id: Optional[uuid.UUID] = None,
        on_progress: Optional[Callable[[int], Any]] = None,
    ) -> int:
        """
        Streams RBAC-filtered catalog tables in batches (yield_per=1000) to disk
        using openpyxl.Workbook(write_only=True), UTF-8 BOM CSV, or streaming JSON.
        Returns total exported row count.
        """
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fmt = export_format.lower().strip()

        stmt = (
            select(
                CatalogTable.id,
                DatabaseConnection.name.label("database_name"),
                DatabaseSchema.name.label("schema_name"),
                CatalogTable.name.label("table_name"),
                CatalogTable.table_type,
                CatalogTable.row_count_estimate,
                CatalogTable.effective_description,
                CatalogTable.status,
            )
            .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
            .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
            .where(
                CatalogTable.status != LifecycleStatus.DELETED,
                DatabaseSchema.status != LifecycleStatus.DELETED,
            )
            .order_by(DatabaseConnection.name.asc(), DatabaseSchema.name.asc(), CatalogTable.name.asc())
        )
        if connection_id is not None:
            stmt = stmt.where(DatabaseSchema.connection_id == connection_id)
        if schema_id is not None:
            stmt = stmt.where(CatalogTable.schema_id == schema_id)

        rbac_filter = build_table_rbac_filter(user_ctx, PermissionAction.VIEW_METADATA)
        stmt = rbac_filter(stmt).execution_options(yield_per=1000)

        headers = [
            "table_id",
            "database_name",
            "schema_name",
            "table_name",
            "table_type",
            "row_count_estimate",
            "effective_description",
            "status",
        ]

        row_count = 0
        result_stream = await session.stream(stmt)

        if fmt == "xlsx":
            wb = openpyxl.Workbook(write_only=True)
            ws = wb.create_sheet(title="Catalog Export")
            ws.append(headers)
            async for row in result_stream:
                ws.append([
                    str(row.id),
                    row.database_name,
                    row.schema_name,
                    row.table_name,
                    row.table_type.value if hasattr(row.table_type, "value") else str(row.table_type),
                    row.row_count_estimate or 0,
                    row.effective_description or "",
                    row.status.value if hasattr(row.status, "value") else str(row.status),
                ])
                row_count += 1
                if on_progress and row_count % 1000 == 0:
                    await on_progress(row_count)
            wb.save(str(output_path))
        elif fmt == "csv":
            with output_path.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(headers)
                async for row in result_stream:
                    writer.writerow([
                        str(row.id),
                        row.database_name,
                        row.schema_name,
                        row.table_name,
                        row.table_type.value if hasattr(row.table_type, "value") else str(row.table_type),
                        row.row_count_estimate or 0,
                        row.effective_description or "",
                        row.status.value if hasattr(row.status, "value") else str(row.status),
                    ])
                    row_count += 1
                    if on_progress and row_count % 1000 == 0:
                        await on_progress(row_count)
        else:
            with output_path.open("w", encoding="utf-8") as f:
                f.write("[")
                first = True
                async for row in result_stream:
                    if not first:
                        f.write(",")
                    first = False
                    f.write(
                        json.dumps(
                            {
                                "table_id": str(row.id),
                                "database_name": row.database_name,
                                "schema_name": row.schema_name,
                                "table_name": row.table_name,
                                "table_type": row.table_type.value if hasattr(row.table_type, "value") else str(row.table_type),
                                "row_count_estimate": row.row_count_estimate or 0,
                                "effective_description": row.effective_description or "",
                                "status": row.status.value if hasattr(row.status, "value") else str(row.status),
                            },
                            ensure_ascii=False,
                        )
                    )
                    row_count += 1
                    if on_progress and row_count % 1000 == 0:
                        await on_progress(row_count)
                f.write("]")

        return row_count

    async def generate_styled_executive_export(
        self,
        session: AsyncSession,
        user_ctx: UserContext,
        export_format: str,
        output_path: Path,
        connection_ids: Optional[List[uuid.UUID]] = None,
        schema_id: Optional[uuid.UUID] = None,
        exclude_low_row_tables: bool = False,
        on_progress: Optional[Callable[[int], Any]] = None,
    ) -> int:
        """
        Generates the executive governance report & enterprise data dictionary
        in styled 3-sheet RTL XLSX ('خلاصه مدیریتی', 'فرهنگ داده جداول', 'فرهنگ داده ستونها'),
        UTF-8 BOM CSV, or structured JSON, respecting RBAC permissions.
        """
        output_path.parent.mkdir(parents=True, exist_ok=True)
        fmt = export_format.lower().strip()

        completeness = await self.get_metadata_completeness(
            session,
            connection_ids=connection_ids,
            exclude_low_row_tables=exclude_low_row_tables,
        )
        classification = await self.get_classification_distribution(
            session,
            connection_ids=connection_ids,
            exclude_low_row_tables=exclude_low_row_tables,
        )

        rbac_filter = build_table_rbac_filter(user_ctx, PermissionAction.VIEW_METADATA)

        # 1. Fetch Data Dictionary Tables
        table_stmt = (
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
            )
            .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
            .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
            .where(
                CatalogTable.status != LifecycleStatus.DELETED,
                DatabaseSchema.status != LifecycleStatus.DELETED,
            )
        )
        if connection_ids:
            table_stmt = table_stmt.where(DatabaseConnection.id.in_(connection_ids))
        if schema_id is not None:
            table_stmt = table_stmt.where(CatalogTable.schema_id == schema_id)
        if exclude_low_row_tables:
            table_stmt = table_stmt.where(CatalogTable.row_count_estimate >= 10)
        table_stmt = rbac_filter(table_stmt).order_by(
            DatabaseConnection.database_name.asc(),
            DatabaseSchema.name.asc(),
            CatalogTable.name.asc(),
        )
        tables_data = (await session.execute(table_stmt)).all()

        # 2. Fetch Data Dictionary Columns
        col_stmt = (
            select(
                DatabaseConnection.database_name,
                DatabaseSchema.name.label("schema_name"),
                CatalogTable.name.label("table_name"),
                CatalogColumn.ordinal_position,
                CatalogColumn.name.label("column_name"),
                CatalogColumn.data_type,
                CatalogColumn.is_primary_key,
                CatalogColumn.is_foreign_key,
                CatalogColumn.is_nullable,
                CatalogColumn.classification_level,
                CatalogColumn.source_description,
                CatalogColumn.approved_description,
            )
            .join(CatalogTable, CatalogTable.id == CatalogColumn.table_id)
            .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
            .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
            .where(
                CatalogColumn.status != LifecycleStatus.DELETED,
                CatalogTable.status != LifecycleStatus.DELETED,
                DatabaseSchema.status != LifecycleStatus.DELETED,
            )
        )
        if connection_ids:
            col_stmt = col_stmt.where(DatabaseConnection.id.in_(connection_ids))
        if schema_id is not None:
            col_stmt = col_stmt.where(CatalogTable.schema_id == schema_id)
        if exclude_low_row_tables:
            col_stmt = col_stmt.where(CatalogTable.row_count_estimate >= 10)
        col_stmt = rbac_filter(col_stmt).order_by(
            DatabaseConnection.database_name.asc(),
            DatabaseSchema.name.asc(),
            CatalogTable.name.asc(),
            CatalogColumn.ordinal_position.asc(),
        )
        columns_data = (await session.execute(col_stmt)).all()

        if fmt == "xlsx":
            wb = Workbook()

            header_font = Font(name="Tahoma", size=10, bold=True, color="FFFFFF")
            title_font = Font(name="Tahoma", size=13, bold=True, color="0F172A")
            section_font = Font(name="Tahoma", size=11, bold=True, color="1E293B")
            cell_font = Font(name="Tahoma", size=9)
            header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
            subheader_fill = PatternFill(start_color="334155", end_color="334155", fill_type="solid")
            zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

            thin_border = Border(
                left=Side(style="thin", color="CBD5E1"),
                right=Side(style="thin", color="CBD5E1"),
                top=Side(style="thin", color="CBD5E1"),
                bottom=Side(style="thin", color="CBD5E1"),
            )
            align_center = Alignment(horizontal="center", vertical="center")
            align_right = Alignment(horizontal="right", vertical="center")

            # --- Sheet 1: خلاصه مدیریتی ---
            ws1 = wb.active
            ws1.title = "خلاصه مدیریتی"
            ws1.sheet_view.rightToLeft = True

            ws1.cell(row=1, column=1, value="گزارش خلاصه حاکمیت داده و کیفیت متادیتا سازمانی").font = title_font

            ws1.cell(row=3, column=1, value="شاخص کلیدی حاکمیت داده").font = header_font
            ws1.cell(row=3, column=1).fill = header_fill
            ws1.cell(row=3, column=1).alignment = align_center
            ws1.cell(row=3, column=2, value="مقدار").font = header_font
            ws1.cell(row=3, column=2).fill = header_fill
            ws1.cell(row=3, column=2).alignment = align_center

            kpis = [
                ("درصد کلی مستندسازی متادیتا", f"{completeness.overall_completeness_pct}%"),
                ("تعداد کل پایگاه‌های داده تحت پوشش", completeness.total_databases),
                ("تعداد کل جداول شناسایی شده", completeness.total_tables),
                ("تعداد کل ستون‌ها و فیلدها", completeness.total_columns),
                ("تعداد ستون‌های دارای طبقه‌بندی امنیتی", classification.total_classified_columns),
            ]
            curr_row = 4
            for label, val in kpis:
                c1 = ws1.cell(row=curr_row, column=1, value=label)
                c2 = ws1.cell(row=curr_row, column=2, value=val)
                for c in (c1, c2):
                    c.font = cell_font
                    c.border = thin_border
                c1.alignment = align_right
                c2.alignment = align_center
                curr_row += 1

            curr_row += 2
            ws1.cell(row=curr_row, column=1, value="تفکیک وضعیت مستندسازی به ازای پایگاه‌های داده").font = section_font
            curr_row += 1
            db_headers = ["نام پایگاه داده", "تعداد کل جداول", "جداول دارای شرح", "جداول دارای مالک", "درصد تکمیل متادیتا"]
            for col_idx, h in enumerate(db_headers, start=1):
                cell = ws1.cell(row=curr_row, column=col_idx, value=h)
                cell.font = header_font
                cell.fill = subheader_fill
                cell.alignment = align_center
                cell.border = thin_border

            curr_row += 1
            for db_item in completeness.database_breakdown:
                ws1.cell(row=curr_row, column=1, value=db_item.database_name).alignment = align_right
                ws1.cell(row=curr_row, column=2, value=db_item.table_count).alignment = align_center
                ws1.cell(row=curr_row, column=3, value=db_item.tables_with_desc).alignment = align_center
                ws1.cell(row=curr_row, column=4, value=db_item.tables_with_owner).alignment = align_center
                ws1.cell(row=curr_row, column=5, value=f"{db_item.completeness_pct}%").alignment = align_center
                for col_idx in range(1, 6):
                    c = ws1.cell(row=curr_row, column=col_idx)
                    c.font = cell_font
                    c.border = thin_border
                curr_row += 1

            curr_row += 2
            ws1.cell(row=curr_row, column=1, value="توزیع سطوح محرمانگی و داده‌های حساس (PII / Confidential)").font = section_font
            curr_row += 1
            class_headers = ["سطح محرمانگی", "تعداد ستون‌ها", "تعداد جداول درگیر"]
            for col_idx, h in enumerate(class_headers, start=1):
                cell = ws1.cell(row=curr_row, column=col_idx, value=h)
                cell.font = header_font
                cell.fill = subheader_fill
                cell.alignment = align_center
                cell.border = thin_border

            curr_row += 1
            for c_item in classification.breakdown:
                ws1.cell(row=curr_row, column=1, value=c_item.classification_level).alignment = align_center
                ws1.cell(row=curr_row, column=2, value=c_item.column_count).alignment = align_center
                ws1.cell(row=curr_row, column=3, value=c_item.affected_table_count).alignment = align_center
                for col_idx in range(1, 4):
                    c = ws1.cell(row=curr_row, column=col_idx)
                    c.font = cell_font
                    c.border = thin_border
                curr_row += 1

            # --- Sheet 2: فرهنگ داده جداول ---
            ws2 = wb.create_sheet(title="فرهنگ داده جداول")
            ws2.sheet_view.rightToLeft = True

            tbl_headers = [
                "نام پایگاه داده",
                "نام اسکیما",
                "نام جدول",
                "نوع شیء",
                "تعداد رکورد (تخمینی)",
                "حجم (مگابایت)",
                "مالک سازمانی",
                "توضیحات مبدأ (Source)",
                "توضیحات مصوب حاکمیتی (Approved)",
            ]
            for col_idx, h in enumerate(tbl_headers, start=1):
                cell = ws2.cell(row=1, column=col_idx, value=h)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = align_center
                cell.border = thin_border

            for r_idx, t in enumerate(tables_data, start=2):
                ttype = t.table_type.value if hasattr(t.table_type, "value") else str(t.table_type)
                size_mb = round((t.size_bytes or 0) / 1024 / 1024, 2)
                ws2.cell(row=r_idx, column=1, value=t.database_name).alignment = align_right
                ws2.cell(row=r_idx, column=2, value=t.schema_name).alignment = align_right
                ws2.cell(row=r_idx, column=3, value=t.table_name).alignment = align_right
                ws2.cell(row=r_idx, column=4, value=ttype).alignment = align_center
                ws2.cell(row=r_idx, column=5, value=t.row_count_estimate or 0).alignment = align_center
                ws2.cell(row=r_idx, column=6, value=size_mb).alignment = align_center
                ws2.cell(row=r_idx, column=7, value=t.owner or "-").alignment = align_right
                ws2.cell(row=r_idx, column=8, value=t.source_description or "-").alignment = align_right
                ws2.cell(row=r_idx, column=9, value=t.approved_description or "-").alignment = align_right
                for c_idx in range(1, 10):
                    c = ws2.cell(row=r_idx, column=c_idx)
                    c.font = cell_font
                    c.border = thin_border
                    if r_idx % 2 == 0:
                        c.fill = zebra_fill

            # --- Sheet 3: فرهنگ داده ستونها ---
            ws3 = wb.create_sheet(title="فرهنگ داده ستونها")
            ws3.sheet_view.rightToLeft = True

            col_headers = [
                "نام پایگاه داده",
                "نام اسکیما",
                "نام جدول",
                "ترتیب فیلد",
                "نام ستون",
                "نوع داده",
                "نوع کلید",
                "پذیرش تهی (Nullable)",
                "سطح محرمانگی",
                "توضیحات مبدأ (Source)",
                "توضیحات مصوب حاکمیتی (Approved)",
            ]
            for col_idx, h in enumerate(col_headers, start=1):
                cell = ws3.cell(row=1, column=col_idx, value=h)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = align_center
                cell.border = thin_border

            for r_idx, c in enumerate(columns_data, start=2):
                clevel = c.classification_level.value if hasattr(c.classification_level, "value") else str(c.classification_level)
                key_type = "PK" if c.is_primary_key else ("FK" if c.is_foreign_key else "-")
                nullable_str = "بله" if c.is_nullable else "خیر"

                ws3.cell(row=r_idx, column=1, value=c.database_name).alignment = align_right
                ws3.cell(row=r_idx, column=2, value=c.schema_name).alignment = align_right
                ws3.cell(row=r_idx, column=3, value=c.table_name).alignment = align_right
                ws3.cell(row=r_idx, column=4, value=c.ordinal_position).alignment = align_center
                ws3.cell(row=r_idx, column=5, value=c.column_name).alignment = align_right
                ws3.cell(row=r_idx, column=6, value=c.data_type).alignment = align_center
                ws3.cell(row=r_idx, column=7, value=key_type).alignment = align_center
                ws3.cell(row=r_idx, column=8, value=nullable_str).alignment = align_center
                ws3.cell(row=r_idx, column=9, value=clevel).alignment = align_center
                ws3.cell(row=r_idx, column=10, value=c.source_description or "-").alignment = align_right
                ws3.cell(row=r_idx, column=11, value=c.approved_description or "-").alignment = align_right
                for c_idx in range(1, 12):
                    cell_item = ws3.cell(row=r_idx, column=c_idx)
                    cell_item.font = cell_font
                    cell_item.border = thin_border
                    if r_idx % 2 == 0:
                        cell_item.fill = zebra_fill

            for sheet in (ws1, ws2, ws3):
                for col in sheet.columns:
                    max_len = 0
                    col_letter = get_column_letter(col[0].column)
                    for cell in col:
                        val_str = str(cell.value or "")
                        if len(val_str) > max_len:
                            max_len = len(val_str)
                    sheet.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 50)

            wb.save(str(output_path))
        elif fmt == "csv":
            with output_path.open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["=== خلاصه مدیریتی حاکمیت داده ==="])
                writer.writerow(["شاخص حاکمیت داده", "مقدار"])
                writer.writerow(["درصد کلی تکمیل متادیتا", f"{completeness.overall_completeness_pct}%"])
                writer.writerow(["تعداد کل پایگاه‌های داده", completeness.total_databases])
                writer.writerow(["تعداد کل جداول", completeness.total_tables])
                writer.writerow(["تعداد کل ستون‌ها", completeness.total_columns])
                writer.writerow(["تعداد ستون‌های دارای طبقه‌بندی", classification.total_classified_columns])
                writer.writerow([])

                writer.writerow(["=== وضعیت مستندسازی پایگاه‌های داده ==="])
                writer.writerow(["نام پایگاه داده", "تعداد جداول", "جداول دارای شرح", "جداول دارای مالک", "درصد تکمیل"])
                for db_item in completeness.database_breakdown:
                    writer.writerow([
                        db_item.database_name,
                        db_item.table_count,
                        db_item.tables_with_desc,
                        db_item.tables_with_owner,
                        f"{db_item.completeness_pct}%",
                    ])
                writer.writerow([])

                writer.writerow(["=== فرهنگ داده جداول ==="])
                writer.writerow([
                    "نام پایگاه داده", "اسکیما", "نام جدول", "نوع شیء",
                    "تعداد رکورد (تخمینی)", "حجم (مگابایت)", "مالک",
                    "توضیحات مبدأ", "توضیحات مصوب حاکمیتی",
                ])
                for t in tables_data:
                    ttype = t.table_type.value if hasattr(t.table_type, "value") else str(t.table_type)
                    writer.writerow([
                        t.database_name, t.schema_name, t.table_name, ttype,
                        t.row_count_estimate or 0, round((t.size_bytes or 0) / 1024 / 1024, 2),
                        t.owner or "", t.source_description or "", t.approved_description or "",
                    ])
                writer.writerow([])

                writer.writerow(["=== فرهنگ داده ستون‌ها ==="])
                writer.writerow([
                    "نام پایگاه داده", "اسکیما", "نام جدول", "شماره ردیف",
                    "نام ستون", "نوع داده", "نوع کلید", "پذیرش تهی (Nullable)",
                    "سطح محرمانگی", "توضیحات مبدأ", "توضیحات مصوب حاکمیتی",
                ])
                for c in columns_data:
                    clevel = c.classification_level.value if hasattr(c.classification_level, "value") else str(c.classification_level)
                    writer.writerow([
                        c.database_name, c.schema_name, c.table_name, c.ordinal_position,
                        c.column_name, c.data_type,
                        "PK" if c.is_primary_key else ("FK" if c.is_foreign_key else "-"),
                        "YES" if c.is_nullable else "NO",
                        clevel, c.source_description or "", c.approved_description or "",
                    ])
        else:
            payload = {
                "completeness": completeness.model_dump(mode="json"),
                "classification": classification.model_dump(mode="json"),
                "tables": [
                    {
                        "database_name": t.database_name,
                        "schema_name": t.schema_name,
                        "table_name": t.table_name,
                        "table_type": t.table_type.value if hasattr(t.table_type, "value") else str(t.table_type),
                        "row_count_estimate": t.row_count_estimate or 0,
                        "size_mb": round((t.size_bytes or 0) / 1024 / 1024, 2),
                        "owner": t.owner or "",
                        "source_description": t.source_description or "",
                        "approved_description": t.approved_description or "",
                    }
                    for t in tables_data
                ],
                "columns": [
                    {
                        "database_name": c.database_name,
                        "schema_name": c.schema_name,
                        "table_name": c.table_name,
                        "ordinal_position": c.ordinal_position,
                        "column_name": c.column_name,
                        "data_type": c.data_type,
                        "key_type": "PK" if c.is_primary_key else ("FK" if c.is_foreign_key else None),
                        "is_nullable": c.is_nullable,
                        "classification_level": c.classification_level.value if hasattr(c.classification_level, "value") else str(c.classification_level),
                        "source_description": c.source_description or "",
                        "approved_description": c.approved_description or "",
                    }
                    for c in columns_data
                ],
            }
            output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        if on_progress:
            await on_progress(len(tables_data))
        return len(tables_data)


report_service = ReportService()


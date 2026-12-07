from __future__ import annotations

import uuid
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.src.api.dependencies.rbac import UserContext, get_current_user
from backend.src.core.database import get_db_session
from backend.src.models.catalog import CatalogTable, DatabaseSchema, LifecycleStatus
from backend.src.models.connections import DatabaseConnection
from backend.src.models.rbac import EntityType, PermissionAction, PermissionEffect
from backend.src.schemas.catalog import TableDetail
from backend.src.services.ai.ollama_service import OllamaService, OllamaServiceError
from backend.src.services.audit.audit_service import record_audit_event
from backend.src.services.catalog.search_service import search_service
from backend.src.services.rbac.category_service import CategoryService

router = APIRouter(prefix="/ai", tags=["AI Copilot"])
table_ai_router = APIRouter(tags=["AI Copilot"])


class AiHealthResponse(BaseModel):
    available: bool
    models: List[str]
    base_url: str
    configured_model: str


@router.get(
    "/health",
    response_model=AiHealthResponse,
    summary="Check local Ollama AI service availability and installed models",
)
async def get_ai_health(
    user_ctx: UserContext = Depends(get_current_user),
) -> AiHealthResponse:
    """Returns local Ollama service availability and available models."""
    service = OllamaService()
    health = await service.check_health()
    return AiHealthResponse(**health)


@table_ai_router.post(
    "/tables/{table_id}/generate-ai-descriptions",
    response_model=TableDetail,
    summary="Generate AI-suggested Persian descriptions for a table and its columns via Ollama",
)
async def generate_ai_descriptions(
    table_id: uuid.UUID,
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> TableDetail:
    """
    Generates Persian business descriptions for a table and its active columns using local Ollama.
    Strictly populates `ai_suggested_description` fields (never overwriting `approved_description`).
    Enforces EDIT_DESCRIPTION RBAC permission and records an immutable AuditLog entry.
    """
    stmt = (
        select(
            CatalogTable,
            DatabaseSchema.name.label("schema_name"),
            DatabaseConnection.database_name.label("database_name"),
        )
        .join(DatabaseSchema, DatabaseSchema.id == CatalogTable.schema_id)
        .join(DatabaseConnection, DatabaseConnection.id == DatabaseSchema.connection_id)
        .where(CatalogTable.id == table_id)
        .options(selectinload(CatalogTable.columns))
    )
    res = await db.execute(stmt)
    row = res.first()
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Table {table_id} not found",
        )

    table: CatalogTable = row[0]
    schema_name: str = row[1]
    database_name: str = row[2]

    if table.status == LifecycleStatus.DELETED:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Table {table_id} not found",
        )

    if not user_ctx.is_superadmin:
        effect = await CategoryService.resolve_effective_permission(
            session=db,
            user_ctx=user_ctx,
            entity_type=EntityType.TABLE,
            entity_id=table.id,
            action=PermissionAction.EDIT_DESCRIPTION,
        )
        if effect != PermissionEffect.ALLOW:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Forbidden: User lacks EDIT_DESCRIPTION permission for table {table_id}",
            )

    active_columns = sorted(
        [c for c in table.columns if c.status != LifecycleStatus.DELETED],
        key=lambda c: c.ordinal_position,
    )

    ai_service = OllamaService()
    try:
        generated = await ai_service.generate_table_and_column_descriptions(
            table=table,
            columns=active_columns,
            database_name=database_name,
            schema_name=schema_name,
        )
    except OllamaServiceError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
        ) from exc

    table_desc = generated.get("table_description") or ""
    if table_desc:
        table.ai_suggested_description = table_desc

    cols_map: Dict[str, str] = generated.get("columns") or {}
    cols_lower_map: Dict[str, str] = {k.lower(): v for k, v in cols_map.items()}
    updated_columns: List[str] = []

    for col in active_columns:
        suggestion = cols_map.get(col.name) or cols_lower_map.get(col.name.lower())
        if suggestion:
            col.ai_suggested_description = suggestion
            updated_columns.append(col.name)

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user_id,
        action="GENERATE_AI_DESCRIPTIONS",
        entity_type=EntityType.TABLE,
        entity_id=table.id,
        diff_jsonb={
            "model": ai_service.llm_model,
            "table_ai_suggested": bool(table_desc),
            "columns_updated_count": len(updated_columns),
            "columns_updated": updated_columns,
        },
        flush=True,
    )
    await db.flush()

    detail = await search_service.get_table_details(
        session=db,
        table_id=table.id,
        user_ctx=user_ctx,
    )
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Table {table_id} could not be retrieved after AI generation",
        )
    return TableDetail(**detail)

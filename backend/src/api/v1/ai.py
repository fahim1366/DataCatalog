from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.src.api.dependencies.rbac import UserContext, get_current_user, user_rule_matches
from backend.src.core.database import get_db_session
from backend.src.models.catalog import CatalogTable, DatabaseSchema, LifecycleStatus
from backend.src.models.connections import DatabaseConnection
from backend.src.models.rbac import EntityType, PermissionAction, PermissionEffect, PermissionRule
from backend.src.schemas.catalog import TableDetail
from backend.src.services.ai.ollama_service import OllamaService, OllamaServiceError
from backend.src.services.ai.rag_service import ask_catalog, index_connection_tables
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


class AiIndexResponse(BaseModel):
    indexed: int
    skipped: int
    total: int


class AiAskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    database: Optional[str] = None
    top_k: int = Field(default=6, ge=1, le=20)


class AiAskSource(BaseModel):
    table_id: uuid.UUID
    database_name: str
    schema_name: str
    table_name: str
    relevance_score: float


class AiAskResponse(BaseModel):
    answer: str
    sources: List[AiAskSource]
    model: str


async def _has_index_permission(db: AsyncSession, user_ctx: UserContext) -> bool:
    """Checks if user is superadmin or holds ALLOW (without DENY) for MANAGE_CONNECTIONS or EDIT_DESCRIPTION."""
    if user_ctx.is_superadmin:
        return True

    allowed_actions = [PermissionAction.MANAGE_CONNECTIONS, PermissionAction.EDIT_DESCRIPTION]
    rules_stmt = select(PermissionRule.action, PermissionRule.effect).where(
        user_rule_matches(user_ctx),
        PermissionRule.action.in_(allowed_actions),
    )
    res = await db.execute(rules_stmt)
    rows = res.all()

    denied = {action for action, effect in rows if effect == PermissionEffect.DENY}
    allowed = {action for action, effect in rows if effect == PermissionEffect.ALLOW}
    return bool(allowed - denied)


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


@router.post(
    "/index",
    response_model=AiIndexResponse,
    summary="Index catalog table metadata embeddings for RAG Copilot",
)
async def index_ai_metadata(
    connection_id: Optional[uuid.UUID] = Query(default=None),
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> AiIndexResponse:
    """
    Triggers vector indexing for active catalog tables (optionally scoped to connection_id).
    Requires MANAGE_CONNECTIONS, EDIT_DESCRIPTION, or superadmin privileges.
    """
    if not await _has_index_permission(db, user_ctx):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: User lacks MANAGE_CONNECTIONS or EDIT_DESCRIPTION permission to index AI metadata.",
        )

    try:
        stats = await index_connection_tables(session=db, connection_id=connection_id)
    except OllamaServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user_id,
        action="INDEX_AI_METADATA",
        entity_type=EntityType.DATABASE,
        entity_id=connection_id or uuid.UUID(int=0),
        diff_jsonb={
            "connection_id": str(connection_id) if connection_id else None,
            **stats,
        },
        flush=True,
    )
    return AiIndexResponse(**stats)


@router.post(
    "/ask",
    response_model=AiAskResponse,
    summary="Ask MetaSphere AI Copilot a question grounded in RBAC-authorized metadata",
)
async def ask_ai_copilot(
    payload: AiAskRequest,
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> AiAskResponse:
    """
    Executes RBAC-filtered hybrid RAG retrieval and Ollama synthesis for Persian/English catalog Q&A.
    """
    try:
        result = await ask_catalog(
            session=db,
            user_ctx=user_ctx,
            question=payload.question,
            database_name=payload.database,
            top_k=payload.top_k,
        )
    except OllamaServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    await record_audit_event(
        session=db,
        actor_username=user_ctx.user.username,
        actor_id=user_ctx.user_id,
        action="AI_COPILOT_QUERY",
        entity_type=EntityType.USER,
        entity_id=user_ctx.user_id,
        diff_jsonb={
            "question": payload.question,
            "database": payload.database,
            "top_k": payload.top_k,
            "sources_count": len(result.get("sources", [])),
        },
        flush=True,
    )
    return AiAskResponse(**result)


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

    cols_map: Dict[str, List[str]] = generated.get("columns") or {}
    cols_lower_map: Dict[str, List[str]] = {k.lower(): v for k, v in cols_map.items()}
    updated_columns: List[str] = []

    for col in active_columns:
        raw_suggestions = cols_map.get(col.name) or cols_lower_map.get(col.name.lower())
        if isinstance(raw_suggestions, str):
            suggestions = [raw_suggestions.strip()] if raw_suggestions.strip() else []
        elif isinstance(raw_suggestions, list):
            suggestions = [str(s).strip() for s in raw_suggestions if s and str(s).strip()][:3]
        else:
            suggestions = []

        if suggestions:
            col.ai_suggested_descriptions = suggestions
            col.ai_suggested_description = suggestions[0]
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

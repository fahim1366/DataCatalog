from __future__ import annotations

import logging
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.src.api.dependencies.rbac import UserContext, get_current_user, user_rule_matches
from backend.src.core.celery_app import has_active_celery_worker
from backend.src.core.config import settings
from backend.src.core.database import get_db_session
from backend.src.models.ai_embeddings import (
    KnowledgeDocument,
    KnowledgeDocumentStatus,
    KnowledgeScopeType,
)
from backend.src.models.async_jobs import AsyncJob, AsyncJobStatus, AsyncJobType
from backend.src.models.catalog import CatalogTable, DatabaseSchema, LifecycleStatus
from backend.src.models.connections import DatabaseConnection
from backend.src.models.identity import User
from backend.src.models.rbac import EntityType, PermissionAction, PermissionEffect, PermissionRule
from backend.src.schemas.catalog import TableDetail
from backend.src.schemas.knowledge import (
    GenerateAiDescriptionsRequest,
    KnowledgeDocumentItem,
    KnowledgeDocumentListResponse,
    TypedAiAskSource,
)
from backend.src.services.ai.knowledge_service import (
    build_knowledge_doc_rbac_filter,
    compute_sha256,
    delete_knowledge_file,
    require_knowledge_mutation_permission,
    save_knowledge_file,
    validate_upload_file,
)
from backend.src.services.ai.ollama_service import OllamaService, OllamaServiceError
from backend.src.services.ai.rag_service import ask_catalog, index_connection_tables
from backend.src.services.workers.tasks import (
    generate_ai_descriptions_async,
    generate_ai_descriptions_task,
)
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


class AiJobAcceptedResponse(BaseModel):
    job_id: uuid.UUID
    table_id: uuid.UUID
    status: str
    status_url: str


class AiJobStatusResponse(BaseModel):
    job_id: uuid.UUID
    status: str
    progress_current: int
    progress_total: int
    error_message: Optional[str] = None


@router.get(
    "/jobs/{job_id}/status",
    response_model=AiJobStatusResponse,
    summary="Poll async AI description generation job status",
)
async def get_ai_job_status(
    job_id: uuid.UUID,
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> AiJobStatusResponse:
    job = await db.get(AsyncJob, job_id)
    if job is None or job.job_type != AsyncJobType.AI_DESCRIPTION_GEN:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI job not found.")
    if job.created_by_user_id != user_ctx.user_id and not user_ctx.is_superadmin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="دسترسی به این عملیات مجاز نیست.")
    return AiJobStatusResponse(
        job_id=job.id,
        status=job.status.value,
        progress_current=job.progress_current,
        progress_total=job.progress_total,
        error_message=job.error_message,
    )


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
    sources: List[TypedAiAskSource]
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
    response_model=AiJobAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Initiate async AI-suggested Persian descriptions generation for a table",
)
async def generate_ai_descriptions(
    table_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    payload: Optional[GenerateAiDescriptionsRequest] = Body(default=None),
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> AiJobAcceptedResponse:
    """
    Dispatches asynchronous AI description generation for a table and its active columns
    to the Celery metadata.fast queue (or FastAPI BackgroundTasks in local development
    when no Celery worker is running). Returns 202 Accepted with polling URL.
    """
    stmt = select(CatalogTable).where(CatalogTable.id == table_id)
    table = (await db.execute(stmt)).scalar_one_or_none()
    if not table or table.status == LifecycleStatus.DELETED:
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

    use_knowledge_docs = payload.use_knowledge_docs if payload is not None else True

    job = AsyncJob(
        id=uuid.uuid4(),
        job_type=AsyncJobType.AI_DESCRIPTION_GEN,
        status=AsyncJobStatus.PENDING,
        created_by_user_id=user_ctx.user_id,
        target_id=table.id,
        params_json={"table_id": str(table.id), "use_knowledge_docs": use_knowledge_docs},
    )
    db.add(job)
    await db.commit()

    is_dev = settings.ENVIRONMENT.lower() in ("development", "dev", "local")
    worker_online = has_active_celery_worker()

    if is_dev and not worker_online:
        logger.info(
            "Celery worker unavailable in %s environment; running AI description job %s via FastAPI BackgroundTasks",
            settings.ENVIRONMENT,
            job.id,
        )
        background_tasks.add_task(
            generate_ai_descriptions_async,
            str(job.id),
            use_knowledge_docs=use_knowledge_docs,
        )
    else:
        if not worker_online:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="سرویس پردازش پس‌زمینه (Celery) در دسترس نیست.",
            )
        try:
            generate_ai_descriptions_task.apply_async(
                args=[str(job.id), str(table.id), use_knowledge_docs],
                queue="metadata.fast",
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="سرویس پردازش پس‌زمینه (Celery) در دسترس نیست.",
            ) from exc

    return AiJobAcceptedResponse(
        job_id=job.id,
        table_id=table.id,
        status=job.status.value,
        status_url=f"/api/v1/ai/jobs/{job.id}/status",
    )


def _to_doc_item(doc: KnowledgeDocument, uploader_username: Optional[str]) -> KnowledgeDocumentItem:
    return KnowledgeDocumentItem(
        id=doc.id,
        title=doc.title,
        filename=doc.filename,
        mime_type=doc.mime_type,
        file_size_bytes=doc.file_size_bytes,
        sha256_hash=doc.sha256_hash,
        scope_type=KnowledgeScopeType(doc.scope_type),
        scope_id=doc.scope_id,
        status=KnowledgeDocumentStatus(doc.status),
        chunk_count=doc.chunk_count,
        error_message=doc.error_message,
        uploaded_by_id=doc.uploaded_by_id,
        uploaded_by_username=uploader_username,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


@router.post(
    "/documents",
    response_model=KnowledgeDocumentItem,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Upload a project knowledge document for async RAG indexing",
)
async def upload_knowledge_document(
    file: UploadFile = File(...),
    scope_type: KnowledgeScopeType = Form(...),
    scope_id: Optional[str] = Form(default=None),
    title: Optional[str] = Form(default=None),
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> KnowledgeDocumentItem:
    from backend.src.services.workers.tasks import index_knowledge_document_task

    parsed_scope_id: Optional[uuid.UUID] = None
    if scope_id is not None and scope_id.strip():
        try:
            parsed_scope_id = uuid.UUID(scope_id.strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="شناسه محدوده (scope_id) نامعتبر است.",
            ) from exc

    await require_knowledge_mutation_permission(db, user_ctx, scope_type, parsed_scope_id)

    file_bytes = await file.read()
    safe_name, mime_type = validate_upload_file(file.filename or "document.txt", file.content_type, file_bytes)
    sha256_hash = compute_sha256(file_bytes)

    doc_id = uuid.uuid4()
    doc_title = (title or "").strip()[:255] or Path(safe_name).stem[:255] or safe_name[:255]
    storage_path = save_knowledge_file(doc_id, safe_name, file_bytes)

    doc = KnowledgeDocument(
        id=doc_id,
        title=doc_title,
        filename=safe_name,
        mime_type=mime_type,
        file_size_bytes=len(file_bytes),
        sha256_hash=sha256_hash,
        storage_path=storage_path,
        scope_type=scope_type.value,
        scope_id=parsed_scope_id,
        status=KnowledgeDocumentStatus.PENDING.value,
        chunk_count=0,
        uploaded_by_id=user_ctx.user_id,
    )
    db.add(doc)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        delete_knowledge_file(storage_path)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="این سند قبلاً در همین محدوده بارگذاری شده است.",
        ) from exc

    await record_audit_event(
        session=db,
        actor_id=user_ctx.user_id,
        actor_username=user_ctx.user.username,
        action="UPLOAD_KNOWLEDGE_DOCUMENT",
        entity_type=EntityType.KNOWLEDGE_DOCUMENT,
        entity_id=doc.id,
        diff_jsonb={
            "title": doc.title,
            "filename": doc.filename,
            "scope_type": doc.scope_type,
            "scope_id": str(doc.scope_id) if doc.scope_id else None,
            "sha256_hash": doc.sha256_hash,
        },
        flush=True,
    )
    await db.commit()
    await db.refresh(doc)

    try:
        index_knowledge_document_task.delay(str(doc.id))
    except Exception as exc:
        logger.warning("Failed to enqueue index_knowledge_document_task for %s: %s", doc.id, exc)

    return _to_doc_item(doc, user_ctx.user.username)


@router.get(
    "/documents",
    response_model=KnowledgeDocumentListResponse,
    summary="List RBAC-authorized project knowledge documents",
)
async def list_knowledge_documents(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    scope_type: Optional[KnowledgeScopeType] = Query(default=None),
    scope_id: Optional[uuid.UUID] = Query(default=None),
    status_filter: Optional[KnowledgeDocumentStatus] = Query(default=None, alias="status"),
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> KnowledgeDocumentListResponse:
    base_stmt = select(KnowledgeDocument, User.username).outerjoin(
        User, User.id == KnowledgeDocument.uploaded_by_id
    )
    base_stmt = build_knowledge_doc_rbac_filter(user_ctx)(base_stmt)

    if scope_type is not None:
        base_stmt = base_stmt.where(KnowledgeDocument.scope_type == scope_type.value)
    if scope_id is not None:
        base_stmt = base_stmt.where(KnowledgeDocument.scope_id == scope_id)
    if status_filter is not None:
        base_stmt = base_stmt.where(KnowledgeDocument.status == status_filter.value)

    count_stmt = select(func.count()).select_from(base_stmt.subquery())
    total = int((await db.execute(count_stmt)).scalar_one() or 0)

    paged_stmt = (
        base_stmt.order_by(KnowledgeDocument.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = (await db.execute(paged_stmt)).all()
    items = [_to_doc_item(doc, username) for doc, username in rows]
    return KnowledgeDocumentListResponse(items=items, total=total, page=page, page_size=page_size)


@router.post(
    "/documents/{document_id}/reindex",
    response_model=KnowledgeDocumentItem,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Re-index an existing knowledge document",
)
async def reindex_knowledge_document(
    document_id: uuid.UUID,
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> KnowledgeDocumentItem:
    from backend.src.services.workers.tasks import index_knowledge_document_task

    doc = await db.get(KnowledgeDocument, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="سند دانش یافت نشد.")

    await require_knowledge_mutation_permission(
        db, user_ctx, KnowledgeScopeType(doc.scope_type), doc.scope_id
    )

    if doc.status in (KnowledgeDocumentStatus.PENDING.value, KnowledgeDocumentStatus.INDEXING.value):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="این سند در حال حاضر در صف یا در حال ایندکس است.",
        )

    doc.status = KnowledgeDocumentStatus.PENDING.value
    doc.error_message = None
    await db.commit()
    await db.refresh(doc)

    uploader = await db.get(User, doc.uploaded_by_id) if doc.uploaded_by_id else None
    try:
        index_knowledge_document_task.delay(str(doc.id))
    except Exception as exc:
        logger.warning("Failed to enqueue reindex for %s: %s", doc.id, exc)

    return _to_doc_item(doc, uploader.username if uploader else None)


@router.delete(
    "/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a knowledge document and its stored file",
)
async def delete_knowledge_document(
    document_id: uuid.UUID,
    user_ctx: UserContext = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    doc = await db.get(KnowledgeDocument, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="سند دانش یافت نشد.")

    await require_knowledge_mutation_permission(
        db, user_ctx, KnowledgeScopeType(doc.scope_type), doc.scope_id
    )

    storage_path = doc.storage_path
    audit_diff = {
        "title": doc.title,
        "filename": doc.filename,
        "scope_type": doc.scope_type,
        "scope_id": str(doc.scope_id) if doc.scope_id else None,
    }
    await db.delete(doc)
    await record_audit_event(
        session=db,
        actor_id=user_ctx.user_id,
        actor_username=user_ctx.user.username,
        action="DELETE_KNOWLEDGE_DOCUMENT",
        entity_type=EntityType.KNOWLEDGE_DOCUMENT,
        entity_id=document_id,
        diff_jsonb=audit_diff,
        flush=True,
    )
    await db.commit()
    delete_knowledge_file(storage_path)
    return Response(status_code=status.HTTP_204_NO_CONTENT)

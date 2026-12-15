from __future__ import annotations

import uuid
from datetime import datetime
from typing import List, Literal, Optional, Union

from pydantic import BaseModel, Field

from backend.src.models.ai_embeddings import KnowledgeDocumentStatus, KnowledgeScopeType


class KnowledgeDocumentItem(BaseModel):
    id: uuid.UUID
    title: str
    filename: str
    mime_type: str
    file_size_bytes: int
    sha256_hash: str
    scope_type: KnowledgeScopeType
    scope_id: Optional[uuid.UUID] = None
    status: KnowledgeDocumentStatus
    chunk_count: int = 0
    error_message: Optional[str] = None
    uploaded_by_id: Optional[uuid.UUID] = None
    uploaded_by_username: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentListResponse(BaseModel):
    items: List[KnowledgeDocumentItem]
    total: int
    page: int
    page_size: int


class TableAiSource(BaseModel):
    source_type: Literal["TABLE"] = "TABLE"
    table_id: uuid.UUID
    database_name: str
    schema_name: str
    table_name: str
    relevance_score: float


class DocumentAiSource(BaseModel):
    source_type: Literal["DOCUMENT"] = "DOCUMENT"
    document_id: uuid.UUID
    document_title: str
    filename: str
    page_number: Optional[int] = None
    relevance_score: float


TypedAiAskSource = Union[TableAiSource, DocumentAiSource]


class GenerateAiDescriptionsRequest(BaseModel):
    use_knowledge_docs: bool = Field(default=True)

# Implementation Plan: Project Document Knowledge Base & Grounded RAG for Data Catalog Curation

**Branch**: `005-rag-knowledge-base` | **Date**: 2026-12-13 | **Spec**: [spec.md](file:///d:/DataCatalog/specs/005-rag-knowledge-base/spec.md)

**Input**: Feature specification from `/specs/005-rag-knowledge-base/spec.md`

## Summary

Add a Zero-Trust, RBAC-scoped Project Document Knowledge Base and Grounded RAG pipeline for both the AI Copilot and Table/Column AI description generation:
1. **Database & Alembic (`018_rag_knowledge_base.py`)**: Create `knowledge_documents` (with per-scope SHA-256 uniqueness) and `knowledge_document_chunks` (with `embedding_jsonb`, `pgvector` `vector(1024)` + HNSW cosine index or `TEXT` fallback, and bilingual Persian/English `TSVECTOR` + GIN index), plus `KNOWLEDGE_DOCUMENT` in `entity_type_enum`.
2. **Async Ingestion (`metadata.bulk`)**: Extract text from `.pdf` (preserving `page_number` via `pypdf`), `.docx` (`python-docx`), `.md`, and `.txt` up to 20 MB; normalize Persian characters; chunk into ~600-token overlapping segments (~100-token overlap); embed via Ollama `bge-m3`; bulk-upsert chunks under Redis distributed lock `lock:knowledge_doc:{id}`.
3. **Zero-Trust RBAC & API (`/api/v1/ai/documents`)**: Enforce `SuperAdmin` for `GLOBAL` mutations, `EDIT_DESCRIPTION` / `MANAGE_CONNECTIONS` (without `DENY`) for `DATABASE`/`SCHEMA`/`CATEGORY` mutations, and SQL-pushed `VIEW_METADATA` filtering (including `category_closure`) on listing and all RAG retrieval. Emit immutable `UPLOAD_KNOWLEDGE_DOCUMENT` and `DELETE_KNOWLEDGE_DOCUMENT` audit logs.
4. **Hybrid RAG & Grounded Curation**: Extend `ask_catalog` (`rag_service.py`) to retrieve across authorized `catalog_table_embeddings` and `knowledge_document_chunks`, returning typed `TABLE` vs `DOCUMENT` citations. Extend `generate_ai_descriptions_task` (`tasks.py` & `ollama_service.py`) with `use_knowledge_docs: bool = True` to inject top 3–5 scoped & RBAC-authorized chunks as `Business Context`.
5. **Persian RTL Frontend (`/ai/knowledge-base`, Copilot Drawer, Table Inspector)**: Dedicated Knowledge Base management page with drag-and-drop uploader, scope selector, live status badges, and permission-gated actions; blue vs purple typed citation chips in `AiCopilotDrawerComponent`; and «استفاده از اسناد پروژه در تولید توضیحات هوشمند» toggle in the Table Inspector.

## Technical Context

**Language/Version**: Python 3.12+ (Backend), TypeScript / Angular 18+ (Frontend)
**Primary Dependencies**: FastAPI, SQLAlchemy 2.0 (async + sync), Alembic, Celery 5.4+ (`metadata.bulk`), Redis, httpx, `pypdf`, `python-docx`, Ollama (`bge-m3`, `qwen2.5:7b`)
**Storage**: PostgreSQL 16+ (with optional `pgvector` extension, `normalize_persian_text`, `TSVECTOR` + GIN), local/mounted filesystem (`KNOWLEDGE_STORAGE_DIR`)
**Testing**: `pytest` + `pytest-asyncio` against real PostgreSQL (Strict Red-Green-Refactor TDD), Angular/Vitest unit tests & `ng build`
**Target Platform**: Linux/Docker containers (dev on Windows)
**Project Type**: Web application (`backend/` + `frontend/`)
**Performance Goals**: Upload acceptance (`202 Accepted`) < 2s; SQL-pushed RBAC + HNSW/GIN hybrid retrieval without N+1 queries or full-table scans
**Constraints**: Max 20 MB upload; UTF-8 without BOM; Persian RTL UI & error messages; Zero-Trust `DENY`-overrides-`ALLOW` RBAC
**Scale/Scope**: Designed for enterprise scale (800 databases, 160k tables, 5M+ columns) with strict pagination and batch chunk upserts

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Compliance | Notes |
|-----------|------------|-------|
| **I. Ambiguity Gate** | PASS | Resolved via `/speckit-clarify` (GLOBAL=SuperAdmin, `use_knowledge_docs` user RBAC filtering, 409 on concurrent re-index). |
| **II. Zero-Laziness & Enterprise Scale** | PASS | Strict limit/offset pagination on `GET /ai/documents`; SQL-pushed `EXISTS` RBAC; bulk PostgreSQL chunk upserts (`ON CONFLICT DO UPDATE`); no `# TODO` or stubs. |
| **III. Strict Red-Green-Refactor TDD** | PASS | Failing `pytest` integration tests written first against real PostgreSQL for RBAC isolation, duplicate hash, chunking/indexing, prompt injection, and audit logging. |
| **IV. Security & Auditing Standards** | PASS | Immutable `UPLOAD_KNOWLEDGE_DOCUMENT` and `DELETE_KNOWLEDGE_DOCUMENT` `AuditLog` entries in same DB transaction. |
| **V. Zero-Trust RBAC & SSRF** | PASS | Centralized `VIEW_METADATA` / `EDIT_DESCRIPTION` / `MANAGE_CONNECTIONS` SQL & service checks with `DENY` precedence; path-traversal-safe storage under `KNOWLEDGE_STORAGE_DIR`. |
| **VI. Migration, Async & Localization** | PASS | Single linear Alembic revision `018_rag_knowledge_base.py` (revises `017_db_user_governance`); Celery `metadata.bulk` + Redis lock; UTF-8 & Persian RTL UI/errors. |

*Post-Phase 1 Re-Check*: All design artifacts (`data-model.md`, `contracts/knowledge-base-api.md`, `research.md`) adhere to all 6 Constitution principles with zero violations.

## Project Structure

### Documentation (this feature)

```text
specs/005-rag-knowledge-base/
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   └── knowledge-base-api.md
└── checklists/
    └── requirements.md
```

### Source Code (repository root)

```text
backend/
├── alembic/versions/
│   └── 018_rag_knowledge_base.py
├── requirements.txt
├── src/
│   ├── core/config.py                          # KNOWLEDGE_STORAGE_DIR
│   ├── models/
│   │   ├── rbac.py                             # EntityType.KNOWLEDGE_DOCUMENT
│   │   ├── ai_embeddings.py                    # KnowledgeDocument, KnowledgeDocumentChunk
│   │   └── __init__.py
│   ├── schemas/knowledge.py                    # Pydantic schemas & typed citations
│   ├── services/
│   │   ├── ai/
│   │   │   ├── knowledge_service.py            # Upload, RBAC filters, extraction, chunking, indexing
│   │   │   ├── rag_service.py                  # Hybrid ask_catalog (TABLE + DOCUMENT)
│   │   │   └── ollama_service.py               # Grounded Business Context prompt injection
│   │   └── workers/tasks.py                    # index_knowledge_document_task & generate_ai_descriptions_async
│   └── api/v1/
│       ├── ai.py                               # /ai/documents endpoints + updated /ai/ask & generate-ai-descriptions
│       └── tables.py                           # (if generate-ai-descriptions lives here; check router)
└── tests/
    └── integration/test_rag_knowledge_base.py  # Red-Green TDD suite

frontend/
└── src/app/
    ├── app.routes.ts                           # /ai/knowledge-base route
    └── features/catalog/
        ├── services/
        │   ├── ai-copilot.service.ts           # Typed citations & knowledge docs API
        │   └── knowledge-base.service.ts       # Knowledge Base CRUD + upload service
        └── components/
            ├── knowledge-base/                 # Persian RTL «پایگاه دانش و اسناد پروژه» page
            ├── ai-copilot-drawer/              # Blue (TABLE) vs Purple (DOCUMENT) chips + KB link
            └── table-inspector/                # «استفاده از اسناد پروژه در تولید توضیحات هوشمند» toggle
```

**Structure Decision**: Web application (`backend/` + `frontend/`) following existing FastAPI/Celery/Alembic and Angular standalone feature architecture.

## Complexity Tracking

No Constitution violations require justification.

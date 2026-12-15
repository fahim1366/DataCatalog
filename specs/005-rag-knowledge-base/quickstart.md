# Quickstart & Validation Guide: Knowledge Base & Grounded RAG

**Feature**: `005-rag-knowledge-base` | **Date**: 2026-12-13

## Prerequisites

1. PostgreSQL running with Alembic migrations applied through `018_rag_knowledge_base`:
   ```powershell
   alembic -c backend/alembic.ini upgrade head
   ```
2. Redis & Celery worker listening on `metadata.bulk` queue (or synchronous test runner for unit/integration tests).
3. Ollama running locally with `bge-m3` (embeddings) and `qwen2.5:7b` (chat/description generation) for live end-to-end verification (mocked HTTP transport in automated pytest suites).
4. `KNOWLEDGE_STORAGE_DIR` writable by both FastAPI and Celery processes.

## Red-Green TDD Validation Scenarios

1. **RBAC Scope Isolation (Zero-Trust)**:
   - Seed a `DATABASE`-scoped document and a `CATEGORY`-scoped document.
   - Verify a user without `VIEW_METADATA` (or with explicit `DENY`) receives `0` items from `GET /api/v1/ai/documents` and `0` document chunks from `ask_catalog` / grounded description retrieval.
   - Verify a non-`SuperAdmin` receives `403 Forbidden` when attempting to upload/reindex/delete a `GLOBAL` document.
2. **Duplicate Hash Rejection & Cross-Scope Allowance**:
   - Upload identical PDF bytes twice to the same `(scope_type, scope_id)` → first returns `202 Accepted` + `UPLOAD_KNOWLEDGE_DOCUMENT` audit log; second returns `409 Conflict`.
   - Upload the same PDF bytes to a different `scope_id` → returns `202 Accepted`.
3. **Async Chunking, Page Preservation & Persian Normalization**:
   - Run `index_knowledge_document_async` on a multi-page PDF and a Persian `.md` file.
   - Verify `knowledge_documents.status == 'READY'`, `chunk_count > 0`, PDF `page_number` preserved on chunks, Arabic `ي`/`ك` normalized to `ی`/`ک`, and `search_vector` populated.
4. **Grounded AI Description Prompt Injection**:
   - Trigger `generate_ai_descriptions_async` with `use_knowledge_docs=True` and verify top 3–5 scoped + RBAC-authorized chunks appear under `Business Context` in the Ollama prompt; with `use_knowledge_docs=False`, verify no document chunks are injected.
5. **Delete & Audit Logging**:
   - Call `DELETE /api/v1/ai/documents/{id}` → returns `204`, removes physical file, cascades chunk deletion, and records `DELETE_KNOWLEDGE_DOCUMENT` in `audit_logs`.
6. **Frontend Build & Component Tests**:
   - Run Angular unit tests (`ng test` / Vitest) and production build (`ng build`) to verify `/ai/knowledge-base`, `AiCopilotDrawerComponent` typed citations (blue table chip vs purple document chip), and Table Inspector toggle («استفاده از اسناد پروژه در تولید توضیحات هوشمند»).

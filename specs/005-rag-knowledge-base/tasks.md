---

description: "Task list for Project Document Knowledge Base & Grounded RAG for Data Catalog Curation"
---

# Tasks: Project Document Knowledge Base & Grounded RAG for Data Catalog Curation

**Input**: Design documents from `/specs/005-rag-knowledge-base/`
**Prerequisites**: [plan.md](file:///d:/DataCatalog/specs/005-rag-knowledge-base/plan.md), [spec.md](file:///d:/DataCatalog/specs/005-rag-knowledge-base/spec.md), [data-model.md](file:///d:/DataCatalog/specs/005-rag-knowledge-base/data-model.md), [contracts/knowledge-base-api.md](file:///d:/DataCatalog/specs/005-rag-knowledge-base/contracts/knowledge-base-api.md), [research.md](file:///d:/DataCatalog/specs/005-rag-knowledge-base/research.md)

**Tests**: Strict Red-Green TDD is explicitly required by the specification and Constitution Principle III. Test tasks MUST be written and verified to fail (Red) before implementing the corresponding production code.

**Organization**: Tasks are grouped by user story to enable independent implementation and testing of each story.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (e.g., `US1`, `US2`, `US3`, `US4`)
- Exact file paths are included in every task description.

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Add document-parsing dependencies and configuration settings required by all stories.

- [X] T001 Add `pypdf` and `python-docx` dependencies to `backend/requirements.txt` and `backend/pyproject.toml`
- [X] T002 [P] Add `KNOWLEDGE_STORAGE_DIR: str = "/var/lib/datacatalog/knowledge"` and `KNOWLEDGE_MAX_FILE_SIZE_BYTES: int = 20 * 1024 * 1024` to `Settings` in `backend/src/core/config.py`

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Database schema, ORM models, and shared Pydantic schemas that ALL user stories depend on.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete.

- [X] T003 Add `KNOWLEDGE_DOCUMENT = "KNOWLEDGE_DOCUMENT"` to `EntityType` enum in `backend/src/models/rbac.py`
- [X] T004 Create linear Alembic migration `backend/alembic/versions/018_rag_knowledge_base.py` (revises `017_db_user_governance`): extend `entity_type_enum` with `'KNOWLEDGE_DOCUMENT'` in autocommit block; create `knowledge_documents` table (`id` UUID PK, `title` VARCHAR(255) NOT NULL, `filename` VARCHAR(255) NOT NULL, `mime_type` VARCHAR(100) NOT NULL, `file_size_bytes` BIGINT NOT NULL, `sha256_hash` VARCHAR(64) NOT NULL, `storage_path` VARCHAR(512) NOT NULL, `scope_type` VARCHAR(20) NOT NULL, `scope_id` UUID NULL, `status` VARCHAR(20) NOT NULL DEFAULT `'PENDING'`, `chunk_count` INTEGER NOT NULL DEFAULT 0, `error_message` TEXT NULL, `uploaded_by_id` UUID FK -> `users.id` ON DELETE SET NULL, `created_at`, `updated_at`), check constraints (`scope_type`, `status`, global `scope_id` nullability), and unique functional index `uq_knowledge_documents_scope_hash` on `(scope_type, COALESCE(scope_id, '00000000-0000-0000-0000-000000000000'::uuid), sha256_hash)`; create `knowledge_document_chunks` table (`id` UUID PK, `document_id` UUID FK -> `knowledge_documents.id` ON DELETE CASCADE, `chunk_index` INTEGER NOT NULL, `page_number` INTEGER NULL, `content_text` TEXT NOT NULL, `embedding_jsonb` JSONB NOT NULL DEFAULT `'[]'::jsonb`, `embedding_vec` `vector(1024)` NULL with HNSW cosine index if `pgvector` available else `TEXT NULL`, persisted `search_vector` `TSVECTOR` combining `simple` + `normalize_persian_text` and `english` with GIN index) and unique index `(document_id, chunk_index)`
- [X] T005 [P] Add `KnowledgeScopeType`, `KnowledgeDocumentStatus`, `KnowledgeDocument`, and `KnowledgeDocumentChunk` SQLAlchemy models in `backend/src/models/ai_embeddings.py` and export them in `backend/src/models/__init__.py`
- [X] T006 [P] Create Pydantic schemas (`KnowledgeDocumentResponse`, `KnowledgeDocumentListResponse`, `TypedAiAskSource`, `TableAiSource`, `DocumentAiSource`, `GenerateAiDescriptionsRequest`) in `backend/src/schemas/knowledge.py`

**Checkpoint**: Foundation ready — run `alembic -c backend/alembic.ini upgrade head` to verify migration applies cleanly before starting user stories.

---

## Phase 3: User Story 1 - Upload, Manage, and Index Project Knowledge Documents (Priority: P1) 🎯 MVP

**Goal**: Authorized stewards can upload `.pdf`, `.docx`, `.md`, and `.txt` files (up to 20 MB) scoped to `GLOBAL`, `DATABASE`, `SCHEMA`, or `CATEGORY`, triggering async extraction, Persian normalization, ~600/100-token chunking, `bge-m3` embedding, bulk chunk upsert, re-indexing, deletion, and immutable audit logging, with a Persian RTL `/ai/knowledge-base` UI.

**Independent Test**: Upload a multi-page Persian/English PDF and a Markdown file, verify `202 Accepted` + `UPLOAD_KNOWLEDGE_DOCUMENT` audit log, reject duplicate hash in same scope (`409`), run `index_knowledge_document_async` to `READY` with `page_number` preserved, verify `409` on concurrent re-index, and delete document with file cleanup + `DELETE_KNOWLEDGE_DOCUMENT` audit log.

### Tests for User Story 1 (Strict Red-Green TDD) ⚠️

> **NOTE: Write these tests FIRST and verify they FAIL before writing implementation code.**

- [X] T007 [US1] Write failing pytest integration tests in `backend/tests/integration/test_rag_knowledge_base.py` covering: valid `.pdf`/`.docx`/`.md`/`.txt` upload (`202 Accepted`), >20 MB (`413`) and unsupported extension (`400`) rejection, duplicate SHA-256 rejection within same scope (`409`) vs allowed in different scope (`202`), `UPLOAD_KNOWLEDGE_DOCUMENT` audit log, async text extraction with PDF `page_number` preservation, Persian `ي`/`ك` normalization, ~600/100-token chunking, bulk upsert to `READY`, `FAILED` status with Persian error on empty/corrupt file, `409` when re-indexing `PENDING`/`INDEXING`, and `DELETE` removing file + DB chunks + `DELETE_KNOWLEDGE_DOCUMENT` audit log

### Implementation for User Story 1

- [X] T008 [US1] Implement file validation (`.pdf`, `.docx`, `.md`, `.txt`, <=20 MB), SHA-256 hashing, safe path storage under `KNOWLEDGE_STORAGE_DIR`, text extraction (`pypdf` preserving `page_number`, `python-docx`, UTF-8 text/Markdown), Persian normalization, and ~600-token / ~100-token overlapping chunker in `backend/src/services/ai/knowledge_service.py`
- [X] T009 [US1] Implement bulk chunk upsert (`ON CONFLICT DO UPDATE` + `embedding_vec` cast when `pgvector` available), document lifecycle status transitions (`PENDING` -> `INDEXING` -> `READY`/`FAILED` with Persian error messages), and delete-with-file-cleanup in `backend/src/services/ai/knowledge_service.py`
- [X] T010 [US1] Implement `index_knowledge_document_async` and Celery task `index_knowledge_document_task` (routed to `metadata.bulk` queue with Redis distributed lock `lock:knowledge_doc:{document_id}`) in `backend/src/services/workers/tasks.py` and register route in `backend/src/core/celery_app.py`
- [X] T011 [US1] Implement `POST /api/v1/ai/documents` (`202 Accepted` + `UPLOAD_KNOWLEDGE_DOCUMENT` audit log), `POST /api/v1/ai/documents/{document_id}/reindex` (`409` if `PENDING`/`INDEXING`), and `DELETE /api/v1/ai/documents/{document_id}` (`204` + `DELETE_KNOWLEDGE_DOCUMENT` audit log) in `backend/src/api/v1/ai.py`
- [X] T012 [US1] Run US1 pytest tests in `backend/tests/integration/test_rag_knowledge_base.py` and verify all US1 tests pass (Green)
- [X] T013 [P] [US1] Create Angular `KnowledgeBaseService` (`uploadDocument`, `listDocuments`, `reindexDocument`, `deleteDocument`) in `frontend/src/app/features/catalog/services/knowledge-base.service.ts`
- [X] T014 [US1] Create Persian RTL «پایگاه دانش و اسناد پروژه» component (`KnowledgeBaseComponent` with drag-and-drop uploader, scope selector for Global/Database/Schema/Category, paginated table with live status badges `در صف`/`در حال ایندکس`/`آماده`/`خطا`, chunk count, uploader, and permission-gated Re-index/Delete actions) in `frontend/src/app/features/catalog/components/knowledge-base/` and register route `/ai/knowledge-base` in `frontend/src/app/app.routes.ts`

**Checkpoint**: User Story 1 is independently functional and verified via pytest and Angular build.

---

## Phase 4: User Story 2 - Zero-Trust Scope Isolation for Document Listing & Retrieval (Priority: P1)

**Goal**: Enforce centralized Zero-Trust RBAC (`SuperAdmin`-only for `GLOBAL` mutations; `EDIT_DESCRIPTION`/`MANAGE_CONNECTIONS` without `DENY` for scoped mutations; SQL-pushed `VIEW_METADATA` with `category_closure` and `DENY`-overrides-`ALLOW` for listing and RAG retrieval).

**Independent Test**: Seed documents in restricted `DATABASE`, `SCHEMA`, and `CATEGORY` scopes, query `GET /api/v1/ai/documents` and chunk retrieval as an unauthorized user and a `DENY`-overridden user, and verify zero restricted documents or chunks are returned; verify non-`SuperAdmin` gets `403` on `GLOBAL` mutations.

### Tests for User Story 2 (Strict Red-Green TDD) ⚠️

- [X] T015 [US2] Write failing pytest integration tests in `backend/tests/integration/test_rag_knowledge_base.py` covering: non-`SuperAdmin` receiving `403` on `GLOBAL` upload/reindex/delete, user without `EDIT_DESCRIPTION`/`MANAGE_CONNECTIONS` (or with `DENY`) receiving `403` on scoped upload/reindex/delete, `GET /api/v1/ai/documents` pagination & `scope_type`/`scope_id`/`status` filters excluding unauthorized `DATABASE`/`SCHEMA`/`CATEGORY` documents, `DENY`-overrides-`ALLOW` precedence, and `category_closure` ancestor inheritance

### Implementation for User Story 2

- [X] T016 [US2] Implement `require_knowledge_mutation_permission` (`SuperAdmin` for `GLOBAL`; `SuperAdmin` or `EDIT_DESCRIPTION`/`MANAGE_CONNECTIONS` without `DENY` on target `DATABASE`/`SCHEMA`/`CATEGORY` scope) in `backend/src/services/ai/knowledge_service.py`
- [X] T017 [US2] Implement SQL-pushed `build_knowledge_doc_rbac_filter` (`GLOBAL` visible to all authenticated users; `DATABASE`, `SCHEMA`, `CATEGORY` filtered via `VIEW_METADATA` `EXISTS` subqueries across User/Group/Role + `category_closure` with `DENY`-overrides-`ALLOW`) in `backend/src/services/ai/knowledge_service.py`
- [X] T018 [US2] Wire `require_knowledge_mutation_permission` into upload/reindex/delete and implement `GET /api/v1/ai/documents` (paginated, `scope_type`/`scope_id`/`status` filters, SQL-pushed RBAC) in `backend/src/api/v1/ai.py`
- [X] T019 [US2] Run US2 pytest tests in `backend/tests/integration/test_rag_knowledge_base.py` and verify all US1 + US2 tests pass (Green)

**Checkpoint**: Zero-Trust RBAC isolation is verified across all Knowledge Base endpoints and SQL queries.

---

## Phase 5: User Story 3 - Hybrid RAG in AI Copilot with Typed Source Citations (Priority: P2)

**Goal**: `ask_catalog` performs hybrid retrieval (vector cosine + bilingual `ts_rank` + keyword overlap) across BOTH authorized `catalog_table_embeddings` AND authorized `knowledge_document_chunks`, returning typed `TABLE` vs `DOCUMENT` citations rendered as blue vs purple chips in `AiCopilotDrawerComponent`.

**Independent Test**: Ask a question matching both a catalog table and an authorized PDF document, verify `ask_catalog` returns both `TABLE` and `DOCUMENT` (with `document_id`, `document_title`, `page_number`) citations while excluding unauthorized documents, and verify `AiCopilotDrawerComponent` renders blue vs purple chips and a Knowledge Base quick link.

### Tests for User Story 3 (Strict Red-Green TDD) ⚠️

- [X] T020 [US3] Write failing pytest integration tests in `backend/tests/integration/test_rag_knowledge_base.py` verifying `ask_catalog` performs hybrid retrieval across both `catalog_table_embeddings` and RBAC-authorized `knowledge_document_chunks`, excludes unauthorized document chunks, and returns typed `TABLE` and `DOCUMENT` citations (`document_id`, `document_title`, `filename`, `page_number`)

### Implementation for User Story 3

- [X] T021 [US3] Implement `retrieve_authorized_knowledge_chunks` (hybrid cosine similarity + bilingual `ts_rank` on `search_vector` + keyword overlap, filtered by `build_knowledge_doc_rbac_filter` and `status = 'READY'`) in `backend/src/services/ai/knowledge_service.py`
- [X] T022 [US3] Update `ask_catalog` in `backend/src/services/ai/rag_service.py` and `POST /api/v1/ai/ask` in `backend/src/api/v1/ai.py` to merge and rank authorized table and document candidates, include document excerpts in the LLM prompt, and return typed `TABLE` vs `DOCUMENT` `sources`
- [X] T023 [US3] Run US3 pytest tests in `backend/tests/integration/test_rag_knowledge_base.py` and verify pass (Green)
- [X] T024 [P] [US3] Update `AiCopilotService` types in `frontend/src/app/features/catalog/services/ai-copilot.service.ts` to model typed `TABLE` vs `DOCUMENT` citations
- [X] T025 [US3] Update `AiCopilotDrawerComponent` (`frontend/src/app/features/catalog/components/ai-copilot-drawer/ai-copilot-drawer.component.ts`, `.html`, `.css`, `.spec.ts`) to render table citations as blue chips, document citations as purple chips showing `filename` and `page_number`, and add a quick link/tab to `/ai/knowledge-base`

**Checkpoint**: Hybrid RAG Copilot with typed citations works end-to-end across backend and UI.

---

## Phase 6: User Story 4 - Grounded AI Description Generation for Catalog Curation (Priority: P2)

**Goal**: `generate_ai_descriptions_task` accepts `use_knowledge_docs: bool = True`, retrieves top 3–5 relevant `READY` chunks scoped to the table's `connection_id`, `schema_id`, or `category_id` (plus `GLOBAL`) and filtered by the requesting user's `VIEW_METADATA` RBAC, and injects them as `Business Context` into the Ollama prompt, controlled by a toggle in the Table Inspector.

**Independent Test**: Trigger `generate_ai_descriptions_async` for a table with `use_knowledge_docs=True` and verify top 3–5 matching scoped + RBAC-authorized chunks are injected under `Business Context` in the prompt (while unrelated or unauthorized chunks are excluded), and verify `use_knowledge_docs=False` injects zero chunks.

### Tests for User Story 4 (Strict Red-Green TDD) ⚠️

- [X] T026 [US4] Write failing pytest integration tests in `backend/tests/integration/test_rag_knowledge_base.py` verifying `generate_ai_descriptions_async` with `use_knowledge_docs=True` injects top 3–5 scoped (`DATABASE`/`SCHEMA`/`CATEGORY`/`GLOBAL`) and user-RBAC-authorized chunks as `Business Context` into the Ollama prompt, excludes unrelated/unauthorized scopes, and injects zero chunks when `use_knowledge_docs=False`

### Implementation for User Story 4

- [X] T027 [US4] Implement `retrieve_table_business_context_chunks` (top 3–5 `READY` chunks scoped to table's `connection_id`, `schema_id`, `category_id` + `GLOBAL`, filtered by requesting user's `VIEW_METADATA` RBAC) in `backend/src/services/ai/knowledge_service.py`
- [X] T028 [US4] Update `OllamaService.generate_descriptions` (or prompt builder) in `backend/src/services/ai/ollama_service.py` to accept optional `business_context_chunks` and inject them as grounded `Business Context`
- [X] T029 [US4] Update `POST /api/v1/tables/{table_id}/generate-ai-descriptions` in `backend/src/api/v1/ai.py` and `generate_ai_descriptions_async` / `generate_ai_descriptions_task` in `backend/src/services/workers/tasks.py` to accept and propagate `use_knowledge_docs: bool = True`
- [X] T030 [US4] Run US4 pytest tests in `backend/tests/integration/test_rag_knowledge_base.py` and verify pass (Green)
- [X] T031 [US4] Add «استفاده از اسناد پروژه در تولید توضیحات هوشمند» toggle (default ON) to Table Inspector AI generation toolbar in `frontend/src/app/features/catalog/catalog-explorer.component.ts` (and template) and pass `use_knowledge_docs` in `frontend/src/app/features/catalog/stores/catalog.store.ts`

**Checkpoint**: Grounded AI description generation is complete and toggleable in the Table Inspector.

---

## Phase 7: Polish & Cross-Cutting Concerns

**Purpose**: Full-suite verification, frontend unit tests/build, and quickstart validation.

- [X] T032 Run full backend `pytest` suite (`backend/tests/integration/test_rag_knowledge_base.py` and existing AI/RBAC tests) against PostgreSQL to confirm zero regressions
- [X] T033 [P] Run Angular unit tests (`ng test` / Vitest) for `ai-copilot-drawer.component.spec.ts`, `catalog-explorer.component.spec.ts`, `catalog.store.spec.ts`, and `knowledge-base` component, plus production `ng build`
- [X] T034 Validate all scenarios in `specs/005-rag-knowledge-base/quickstart.md`

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies — start immediately (`T001`, `T002` in parallel).
- **Foundational (Phase 2)**: Depends on Phase 1 (`T003` -> `T004`, with `T005` & `T006` in parallel after/alongside). BLOCKS all user stories.
- **User Story 1 (Phase 3 - P1)**: Depends on Phase 2. Delivers MVP Knowledge Base upload, async chunking/indexing, re-index, delete, and `/ai/knowledge-base` UI.
- **User Story 2 (Phase 4 - P1)**: Depends on Phase 2 and `knowledge_service.py` / `/ai/documents` from US1 (`T008`–`T011`). Enforces Zero-Trust RBAC on mutations and listing.
- **User Story 3 (Phase 5 - P2)**: Depends on Phase 2 and US2 RBAC filters (`T017`). Integrates hybrid RAG into `ask_catalog` and `AiCopilotDrawerComponent`.
- **User Story 4 (Phase 6 - P2)**: Depends on Phase 2 and US2 RBAC filters (`T017`). Integrates grounded `Business Context` into `generate_ai_descriptions_task` and Table Inspector.
- **Polish (Phase 7)**: Depends on all desired user stories being complete.

### Parallel Opportunities

- `T001` & `T002` (Phase 1) can run in parallel.
- `T005` & `T006` (Phase 2) can run in parallel once `T003` is set.
- Backend and frontend tasks within US1 (`T013` alongside backend `T008`–`T011`), US3 (`T024` alongside backend `T021`–`T022`), and US4 can be developed in parallel once API contracts are fixed.
- US3 and US4 can proceed in parallel after US2 (`T017`) is complete.

---

## Implementation Strategy

### MVP First (User Story 1 + User Story 2)
1. Complete Phase 1 (Setup) + Phase 2 (Foundational Migration `018_rag_knowledge_base.py` & Models).
2. Complete Phase 3 (US1: Upload, Async Chunking/Indexing, Re-index, Delete, `/ai/knowledge-base` UI).
3. Complete Phase 4 (US2: Zero-Trust SQL-pushed RBAC & Listing).
4. **STOP and VALIDATE**: Verify end-to-end document ingestion and strict RBAC isolation.

### Incremental Delivery
5. Add Phase 5 (US3: Hybrid RAG in AI Copilot + Typed Citations UI).
6. Add Phase 6 (US4: Grounded AI Description Generation + Table Inspector Toggle).
7. Complete Phase 7 (Full Regression Suite + Angular Build).

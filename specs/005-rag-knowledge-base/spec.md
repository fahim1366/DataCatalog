# Feature Specification: Project Document Knowledge Base & Grounded RAG for Data Catalog Curation

**Feature Branch**: `005-rag-knowledge-base`

**Created**: 2026-12-13

**Status**: Draft

**Input**: User description: "Project Document Knowledge Base & Grounded RAG for Data Catalog Curation (Phase 4 - 004-rag-knowledge-base)"

## Clarifications

### Session 2026-12-13

- Q: Who should be allowed to upload, re-index, or delete documents with a `GLOBAL` scope? → A: Only `SuperAdmin` can upload, re-index, or delete `GLOBAL` documents.
- Q: When generating AI descriptions for a table using project documents, should retrieved document chunks also be filtered by the requesting user's `VIEW_METADATA` permissions? → A: Filter by BOTH the table's matching scopes (`DATABASE`, `SCHEMA`, `CATEGORY`, `GLOBAL`) AND the requesting user's `VIEW_METADATA` RBAC.
- Q: How should the system handle a re-index request for a document whose current status is `PENDING` or `INDEXING`? → A: Reject the re-index request with a conflict error until the current indexing job finishes (`READY` or `FAILED`).

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Upload, Manage, and Index Project Knowledge Documents (Priority: P1)

Data stewards and administrators need to upload project documentation—such as data dictionaries, business glossaries, architecture specifications, and domain manuals in PDF, Word, Markdown, or plain text formats—into a centralized Persian RTL Knowledge Base («پایگاه دانش و اسناد پروژه»). Each document is assigned an access scope (Global, Database, Schema, or Category) so that sensitive project documents are only visible to authorized users. Once uploaded, the system asynchronously extracts text (preserving PDF page numbers), normalizes Persian characters, splits content into overlapping chunks, indexes them for hybrid semantic and keyword search, and updates the document's live status (`در صف`, `در حال ایندکس`, `آماده`, `خطا`). Authorized stewards can also re-index or delete documents, with all upload and deletion actions recorded in the immutable audit log.

**Why this priority**: Without a secure, scoped, and indexed document repository, neither the AI Copilot nor automated catalog curation can use project documentation as grounded context.

**Independent Test**: Can be fully tested by uploading a sample Persian/English PDF or Markdown document scoped to a specific database, verifying that an immutable upload audit event is recorded, observing the document transition from queued to ready with extracted chunks, and confirming that duplicate uploads in the same scope are rejected while authorized stewards can re-index or delete the document.

**Acceptance Scenarios**:

1. **Given** an authorized steward with edit or connection management permissions on a target database, **When** they upload a valid PDF, Word, Markdown, or text file (up to 20 MB) scoped to that database, **Then** the system stores the file, creates a queued document record, logs an immutable upload audit event, dispatches background indexing, and returns an accepted confirmation immediately without blocking.
2. **Given** a document is queued for indexing, **When** the background indexing job processes it, **Then** the system extracts text (preserving page numbers for PDFs), normalizes Persian text, splits it into overlapping chunks, generates search representations, stores the chunks, and marks the document as ready (`آماده`) with its final chunk count.
3. **Given** a document with identical content (matching cryptographic hash) already exists in the same scope, **When** a user attempts to upload the same file to that scope again, **Then** the system rejects the duplicate upload with a clear Persian error message.
4. **Given** a document fails during extraction or indexing (e.g., corrupted or unreadable file), **When** the background job encounters the error, **Then** the document status is marked as failed (`خطا`) with a descriptive Persian error message, and an authorized user can later trigger re-indexing.
5. **Given** an authorized steward views the Knowledge Base page, **When** they delete a document, **Then** the stored file, document record, and all associated chunks are removed, and an immutable deletion audit event is recorded.

---

### User Story 2 - Zero-Trust Scope Isolation for Document Listing & Retrieval (Priority: P1)

Enterprise organizations store sensitive domain and project specifications across hundreds of databases and categories. Every document listing query and every retrieval query must enforce strict zero-trust access control at the data layer so that users only see and retrieve chunks from Global documents or from Database, Schema, or Category scopes where they hold metadata viewing permission (with explicit Deny rules overriding Allow rules).

**Why this priority**: Preventing unauthorized leakage of restricted project documents through search or AI answers is a non-negotiable security requirement.

**Independent Test**: Can be fully tested by creating documents scoped to a restricted database and a restricted category, querying the document list and retrieval endpoints as a user without view permission (or with an explicit Deny) on those scopes, and verifying zero restricted documents or chunks are returned.

**Acceptance Scenarios**:

1. **Given** a document scoped to a restricted database or category, **When** a user without metadata viewing permission (or with an explicit Deny) on that scope lists documents or asks the AI Copilot a question matching that document's content, **Then** the restricted document and its chunks are completely excluded from both the document list and the retrieved context.
2. **Given** a user lacks edit and connection management permissions on a target scope, **When** they attempt to upload, re-index, or delete a document in that scope, **Then** the system denies the action with an authorization error.
3. **Given** a document is scoped to a parent category in the category hierarchy, **When** a user has metadata viewing permission inherited or granted on that category scope, **Then** the user can view and retrieve that document according to the category hierarchy rules.

---

### User Story 3 - Hybrid RAG in AI Copilot with Typed Source Citations (Priority: P2)

Business analysts and data consumers ask questions in the AI Copilot drawer about tables, columns, and business rules. The Copilot performs hybrid retrieval (combining semantic similarity, bilingual Persian/English full-text ranking, and keyword overlap) across both authorized catalog table metadata and authorized project knowledge document chunks. In the Copilot response UI, citations clearly distinguish between catalog tables (blue badge) and project documents (purple badge displaying the document filename and page number).

**Why this priority**: Combining structured catalog metadata with unstructured project documentation transforms the Copilot from a schema lookup tool into a grounded domain assistant with verifiable citations.

**Independent Test**: Can be fully tested by asking the Copilot a question whose answer spans both a catalog table and an uploaded PDF document, verifying that the response cites both sources, and confirming the UI renders table citations as blue badges and document citations as purple badges with filename and page number.

**Acceptance Scenarios**:

1. **Given** authorized catalog tables and authorized indexed knowledge documents exist, **When** a user submits a question in the AI Copilot drawer, **Then** the retrieval engine searches both table metadata and document chunks using hybrid ranking and returns typed citations distinguishing table sources from document sources (including document identifier, title, and page number).
2. **Given** the Copilot returns mixed citations, **When** the AI Copilot drawer renders the response, **Then** table citations appear as distinct blue chips and document citations appear as distinct purple chips showing the filename and page number (when available).
3. **Given** the user clicks the Knowledge Base quick link/tab inside the AI Copilot drawer, **When** they navigate to the Knowledge Base page, **Then** they can manage or inspect project documents directly.

---

### User Story 4 - Grounded AI Description Generation for Catalog Curation (Priority: P2)

Data stewards curating table and column descriptions in the Table Inspector can enable or disable grounded project context («استفاده از اسناد پروژه در تولید توضیحات هوشمند», enabled by default). When enabled, before generating AI descriptions for a table and its columns, the system retrieves the top 3 to 5 most relevant document chunks scoped to that table's database connection, schema, or category (plus Global documents) and injects them as grounded business context into the generation prompt.

**Why this priority**: Grounding automated description generation in official project documentation dramatically improves accuracy, domain terminology alignment, and reduces hallucinations during catalog curation.

**Independent Test**: Can be fully tested by uploading a document defining domain terms for a specific table's schema, triggering AI description generation from the Table Inspector with the toggle enabled, and verifying that the top relevant scoped document chunks are injected into the prompt as business context (and omitted when the toggle is disabled).

**Acceptance Scenarios**:

1. **Given** a table belongs to a specific database connection, schema, and/or category, **When** a steward triggers AI description generation with the project documents toggle enabled (default), **Then** the system retrieves the top 3 to 5 relevant document chunks from that table's matching scopes and Global scope and injects them as business context into the AI generation prompt.
2. **Given** a steward disables the «استفاده از اسناد پروژه در تولید توضیحات هوشمند» toggle in the Table Inspector, **When** they trigger AI description generation, **Then** no knowledge document chunks are retrieved or injected into the generation prompt.
3. **Given** a document belongs to an unrelated database or category scope, **When** AI description generation runs for a table, **Then** chunks from unrelated scopes are not injected into the table's generation prompt.

---

### Edge Cases

- What happens when an uploaded file exceeds the 20 MB size limit or has an unsupported file extension/MIME type? The system rejects the upload immediately with a clear Persian validation error before saving or queuing.
- What happens when an uploaded PDF contains only scanned images with no extractable text, or a Markdown/text file is empty? The background worker marks the document as failed (`خطا`) with an informative Persian error message rather than storing empty chunks.
- What happens when the same file is uploaded to two *different* scopes (e.g., Database A and Database B)? Both uploads succeed independently because uniqueness is enforced per scope.
- What happens when a document is deleted while its indexing job is still queued or running? The deletion removes the record and file, and the background job handles the missing document gracefully without crashing or recreating orphaned chunks.
- What happens when the embedding service or database vector extension is unavailable? The system records a clear failure state on indexing if embeddings cannot be generated, while keyword/full-text search remains resilient and vector storage gracefully falls back when native vector indexing is not installed.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST store project knowledge documents with metadata including unique identifier, title, original filename, MIME type, file size in bytes, SHA-256 content hash, storage path, scope type (`GLOBAL`, `DATABASE`, `SCHEMA`, `CATEGORY`), optional scope identifier, lifecycle status (`PENDING`, `INDEXING`, `READY`, `FAILED`), chunk count, optional error message, uploader reference, and timestamps.
- **FR-002**: System MUST enforce uniqueness per `(scope_type, scope_id, sha256_hash)` (treating `GLOBAL` null scope consistently) to prevent duplicate document uploads within the same scope while allowing the same document in different scopes.
- **FR-003**: System MUST store extracted document chunks linked to their parent document with cascade deletion, recording chunk index, optional page number, normalized text content, vector embeddings (supporting native vector indexing when available with a compatible fallback), and a persisted bilingual (Persian-normalized and English) full-text search index.
- **FR-004**: System MUST accept file uploads in PDF (`.pdf`), Word (`.docx`), Markdown (`.md`), and plain text (`.txt`) formats up to 20 MB, persist the file to the configured knowledge storage directory, create a `PENDING` document record, record an immutable `UPLOAD_KNOWLEDGE_DOCUMENT` audit log entry, dispatch asynchronous indexing, and return `202 Accepted`.
- **FR-005**: The asynchronous indexing pipeline MUST extract text (preserving page numbers for PDF documents), normalize Persian characters, split text into overlapping chunks (approximately 600 tokens with approximately 100-token overlap), generate embeddings, bulk-upsert chunks, and update document status to `READY` (or `FAILED` with a Persian error message on failure).
- **FR-006**: System MUST enforce centralized Zero-Trust RBAC on all Knowledge Base operations:
  - Upload, re-index, and delete operations for `GLOBAL`-scoped documents MUST require `SuperAdmin`.
  - Upload, re-index, and delete operations for `DATABASE`, `SCHEMA`, or `CATEGORY`-scoped documents MUST require `SuperAdmin` or `EDIT_DESCRIPTION` / `MANAGE_CONNECTIONS` permission (without `DENY`) on the target scope.
  - Document listing (with pagination and filters for `scope_type`, `scope_id`, and `status`) and all RAG retrieval queries MUST filter results at the database query level by `VIEW_METADATA` permission across `DATABASE`, `SCHEMA`, and `CATEGORY` (including category hierarchy closure), with `GLOBAL` documents accessible to authenticated users.
- **FR-007**: System MUST provide document deletion that removes both the stored physical file and database records (cascading to chunks) and records an immutable `DELETE_KNOWLEDGE_DOCUMENT` audit log entry.
- **FR-008**: System MUST provide a re-index action for existing documents in `READY` or `FAILED` status that resets status, re-runs the asynchronous chunking and embedding pipeline, and replaces prior chunks cleanly; re-index requests while a document is `PENDING` or `INDEXING` MUST be rejected with a conflict error.
- **FR-009**: The AI Copilot retrieval workflow MUST perform hybrid retrieval (combining vector cosine similarity, bilingual full-text ranking, and keyword overlap) across both authorized catalog tables and authorized knowledge document chunks, returning typed citations distinguishing `TABLE` vs `DOCUMENT` (with `document_id`, `document_title`, and `page_number`).
- **FR-010**: The Table Inspector AI description generation workflow MUST accept an optional `use_knowledge_docs` flag (defaulting to `true`); when enabled, it MUST retrieve the top 3 to 5 relevant chunks scoped to the table's connection/database, schema, or category (plus `GLOBAL`)—further filtered by the requesting user's `VIEW_METADATA` RBAC permissions—and inject them as grounded `Business Context` into the generation prompt.
- **FR-011**: System MUST provide a dedicated Persian RTL Knowledge Base page («پایگاه دانش و اسناد پروژه» at `/ai/knowledge-base`) and a quick link/tab from the AI Copilot drawer, featuring a drag-and-drop uploader with scope selector (`Global`, `Database`, `Schema`, `Category`), a paginated documents table with live status badges (`در صف`, `در حال ایندکس`, `آماده`, `خطا`), chunk counts, uploader details, and permission-gated Re-index and Delete actions.
- **FR-012**: The AI Copilot drawer MUST visually distinguish table citations (blue chip) from document citations (purple chip displaying filename and page number), and the Table Inspector AI generation toolbar MUST include a toggle «استفاده از اسناد پروژه در تولید توضیحات هوشمند» (default ON).

### Key Entities

- **Knowledge Document**: Represents an uploaded project reference file, its file metadata and cryptographic hash, its RBAC scope (`GLOBAL`, `DATABASE`, `SCHEMA`, or `CATEGORY` with optional target entity ID), its processing lifecycle status (`PENDING`, `INDEXING`, `READY`, `FAILED`), chunk count, and uploader.
- **Knowledge Document Chunk**: Represents a single overlapping text segment extracted from a Knowledge Document, including its sequential index, optional PDF page number, text content, semantic embedding vector, and bilingual full-text search representation.
- **Typed RAG Citation**: Represents a source attribution returned by the AI Copilot, distinguishing between a catalog `TABLE` source and a `DOCUMENT` source (carrying document ID, title, and page number).

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Authorized users can upload a valid project document up to 20 MB and receive an immediate accepted confirmation in under 2 seconds, with background indexing completing asynchronously without blocking other catalog operations.
- **SC-002**: 100% of restricted documents (where the requesting user lacks metadata viewing permission or has an explicit Deny on the document's database, schema, or category scope) are excluded from both document listing results and AI Copilot / description generation retrieval results.
- **SC-003**: Duplicate document uploads within the same scope are rejected 100% of the time, while identical documents uploaded to distinct scopes succeed independently.
- **SC-004**: 100% of document upload and deletion actions produce corresponding immutable audit log entries with actor, timestamp, and target document details.
- **SC-005**: AI Copilot responses citing project documents display distinct visual badges distinguishing table sources from document sources (including filename and page number) in 100% of grounded responses.
- **SC-006**: When grounded context is enabled for table description generation, 3 to 5 relevant chunks from matching scopes (plus Global) are injected into the generation prompt; when disabled, zero document chunks are injected.

## Assumptions

- Existing authentication, centralized RBAC permission evaluation (including `category_closure` hierarchy and `DENY`-overrides-`ALLOW`), and immutable audit logging infrastructure are reused.
- For `GLOBAL`-scoped documents (`scope_type = GLOBAL`, `scope_id = NULL`), upload, re-index, and delete actions require `SuperAdmin` (since there is no specific database, schema, or category target on which to evaluate `EDIT_DESCRIPTION` or `MANAGE_CONNECTIONS`), while all authenticated users can view and retrieve `GLOBAL` documents.
- Existing background task queue (`metadata.bulk`), embedding model (`bge-m3` via Ollama), and Persian text normalization utilities are available and reused for document indexing.
- Physical files are stored on a local or mounted filesystem directory configured via `KNOWLEDGE_STORAGE_DIR` (accessible to both the API server and background workers).

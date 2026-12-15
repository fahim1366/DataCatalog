# Data Model: Project Document Knowledge Base & Grounded RAG

**Feature**: `005-rag-knowledge-base` | **Date**: 2026-12-13

## Enumerations

### `KnowledgeScopeType`
- `GLOBAL` — Organization-wide document (`scope_id` MUST be `NULL`)
- `DATABASE` — Scoped to a `database_connections.id` (`scope_id` MUST be non-null UUID)
- `SCHEMA` — Scoped to a `database_schemas.id` (`scope_id` MUST be non-null UUID)
- `CATEGORY` — Scoped to a `categories.id` (`scope_id` MUST be non-null UUID)

### `KnowledgeDocumentStatus`
- `PENDING` — Saved and queued for background indexing (`در صف`)
- `INDEXING` — Background worker actively extracting/chunking/embedding (`در حال ایندکس`)
- `READY` — All chunks indexed and available for RAG (`آماده`)
- `FAILED` — Extraction or indexing failed with `error_message` (`خطا`)

### `EntityType` (Extension)
- Add `KNOWLEDGE_DOCUMENT` to existing `entity_type_enum` for immutable `audit_logs` records (`UPLOAD_KNOWLEDGE_DOCUMENT`, `DELETE_KNOWLEDGE_DOCUMENT`).

---

## Tables

### 1. `knowledge_documents`

| Column | Type | Constraints / Default | Notes |
|--------|------|-----------------------|-------|
| `id` | `UUID` | PK, `server_default=gen_random_uuid()` | Document identifier |
| `title` | `VARCHAR(255)` | `NOT NULL` | Display title (defaults to filename stem if omitted) |
| `filename` | `VARCHAR(255)` | `NOT NULL` | Original sanitized filename |
| `mime_type` | `VARCHAR(100)` | `NOT NULL` | Validated MIME type |
| `file_size_bytes` | `BIGINT` | `NOT NULL` | File size (max 20 MB = 20,971,520 bytes) |
| `sha256_hash` | `VARCHAR(64)` | `NOT NULL` | Lowercase hex SHA-256 digest of file bytes |
| `storage_path` | `VARCHAR(512)` | `NOT NULL` | Path on disk under `KNOWLEDGE_STORAGE_DIR` |
| `scope_type` | `VARCHAR(20)` | `NOT NULL` | `GLOBAL`, `DATABASE`, `SCHEMA`, `CATEGORY` |
| `scope_id` | `UUID` | `NULL` | Target entity UUID (`NULL` iff `scope_type = 'GLOBAL'`) |
| `status` | `VARCHAR(20)` | `NOT NULL`, default `'PENDING'` | `PENDING`, `INDEXING`, `READY`, `FAILED` |
| `chunk_count` | `INTEGER` | `NOT NULL`, default `0` | Number of indexed chunks |
| `error_message` | `TEXT` | `NULL` | Persian error description when `FAILED` |
| `uploaded_by_id` | `UUID` | `FK -> users.id ON DELETE SET NULL`, `NULL` | Uploader reference |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL`, `server_default=clock_timestamp()` | Creation timestamp |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL`, `server_default=clock_timestamp()` | Last update timestamp |

**Indexes & Constraints**:
- `uq_knowledge_documents_scope_hash`: Unique functional index on `(scope_type, COALESCE(scope_id, '00000000-0000-0000-0000-000000000000'::uuid), sha256_hash)`
- `ix_knowledge_documents_scope`: `(scope_type, scope_id)`
- `ix_knowledge_documents_status`: `(status)`
- `ck_knowledge_documents_scope_type`: `scope_type IN ('GLOBAL', 'DATABASE', 'SCHEMA', 'CATEGORY')`
- `ck_knowledge_documents_status`: `status IN ('PENDING', 'INDEXING', 'READY', 'FAILED')`
- `ck_knowledge_documents_global_scope_id`: `(scope_type = 'GLOBAL' AND scope_id IS NULL) OR (scope_type <> 'GLOBAL' AND scope_id IS NOT NULL)`

---

### 2. `knowledge_document_chunks`

| Column | Type | Constraints / Default | Notes |
|--------|------|-----------------------|-------|
| `id` | `UUID` | PK, `server_default=gen_random_uuid()` | Chunk identifier |
| `document_id` | `UUID` | `FK -> knowledge_documents.id ON DELETE CASCADE`, `NOT NULL` | Parent document |
| `chunk_index` | `INTEGER` | `NOT NULL` | 0-based sequential index within document |
| `page_number` | `INTEGER` | `NULL` | 1-based PDF page number (`NULL` for non-PDFs) |
| `content_text` | `TEXT` | `NOT NULL` | Normalized chunk text (~600 tokens, ~100 overlap) |
| `embedding_jsonb` | `JSONB` | `NOT NULL`, `server_default='[]'::jsonb` | Fallback embedding vector |
| `embedding_vec` | `vector(1024)` / `TEXT` | `NULL` | `vector(1024)` if `pgvector` available, else `TEXT` |
| `search_vector` | `TSVECTOR` | `GENERATED ALWAYS AS (...) STORED` | `to_tsvector('simple', normalize_persian_text(content_text)) || to_tsvector('english', content_text)` |

**Indexes & Constraints**:
- `uq_knowledge_chunks_doc_idx`: Unique `(document_id, chunk_index)`
- `idx_knowledge_chunks_search_vector_gin`: `GIN (search_vector)`
- `idx_knowledge_chunks_vec_hnsw`: `HNSW (embedding_vec vector_cosine_ops) WITH (m = 16, ef_construction = 64)` (created when `pgvector` is available)

---

## State Transitions

```text
  [Upload] ──► PENDING ──► INDEXING ──► READY
                  ▲            │          │
                  │            ▼          │
                  └──────── FAILED ◄──────┘ (on re-index failure)
                  ▲                       │
                  └────── [Re-index] ─────┘ (allowed only from READY or FAILED)
```
- **Re-index guard**: Attempting to re-index while `status IN ('PENDING', 'INDEXING')` MUST return `409 Conflict`.
- **Delete**: Allowed in any status; removes DB record (cascades to chunks), deletes physical file from `KNOWLEDGE_STORAGE_DIR`, and writes `DELETE_KNOWLEDGE_DOCUMENT` to `audit_logs`.

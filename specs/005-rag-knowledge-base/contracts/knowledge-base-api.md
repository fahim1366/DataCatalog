# API & UI Contracts: Knowledge Base & Grounded RAG

**Feature**: `005-rag-knowledge-base` | **Date**: 2026-12-13

## 1. Knowledge Base Endpoints (`/api/v1/ai/documents`)

### 1.1 Upload Document — `POST /api/v1/ai/documents`
- **Auth / RBAC**:
  - `GLOBAL`: `SuperAdmin` only (`403` otherwise).
  - `DATABASE` / `SCHEMA` / `CATEGORY`: `SuperAdmin` or `EDIT_DESCRIPTION` / `MANAGE_CONNECTIONS` (without `DENY`) on target `scope_id` (`403` otherwise).
- **Request**: `multipart/form-data`
  - `file`: Binary file (`.pdf`, `.docx`, `.md`, `.txt`, max 20 MB)
  - `scope_type`: `GLOBAL | DATABASE | SCHEMA | CATEGORY`
  - `scope_id`: `UUID` (required if `scope_type != GLOBAL`, must be omitted/null if `GLOBAL`)
  - `title`: `string` (optional, max 255; defaults to filename without extension)
- **Validation & Errors**:
  - Unsupported extension/MIME → `400 Bad Request` (Persian message)
  - File > 20 MB → `413 Payload Too Large` (Persian message)
  - Target `scope_id` does not exist → `404 Not Found`
  - Duplicate `(scope_type, scope_id, sha256_hash)` → `409 Conflict` (`"این سند قبلاً در همین محدوده بارگذاری شده است."`)
- **Side Effects**:
  - Saves file under `KNOWLEDGE_STORAGE_DIR`
  - Inserts `knowledge_documents` row (`status = PENDING`)
  - Inserts `AuditLog` (`action = "UPLOAD_KNOWLEDGE_DOCUMENT"`, `entity_type = KNOWLEDGE_DOCUMENT`, `entity_id = doc.id`)
  - Dispatches `index_knowledge_document_task` to Celery queue `metadata.bulk`
- **Response (`202 Accepted`)**:
```json
{
  "id": "uuid",
  "title": "string",
  "filename": "string",
  "mime_type": "string",
  "file_size_bytes": 12345,
  "sha256_hash": "64-hex",
  "scope_type": "DATABASE",
  "scope_id": "uuid",
  "status": "PENDING",
  "chunk_count": 0,
  "error_message": null,
  "uploaded_by_id": "uuid",
  "uploaded_by_username": "string",
  "created_at": "iso8601",
  "updated_at": "iso8601"
}
```

---

### 1.2 List Documents — `GET /api/v1/ai/documents`
- **Auth / RBAC**: Authenticated user; SQL-pushed `VIEW_METADATA` filter on `DATABASE`, `SCHEMA`, and `CATEGORY` (via `category_closure`) with `DENY` overrides `ALLOW`; `GLOBAL` visible to all authenticated users.
- **Query Params**:
  - `page` (int, >=1, default 1)
  - `page_size` (int, 1..100, default 20)
  - `scope_type` (optional `GLOBAL | DATABASE | SCHEMA | CATEGORY`)
  - `scope_id` (optional `UUID`)
  - `status` (optional `PENDING | INDEXING | READY | FAILED`)
- **Response (`200 OK`)**:
```json
{
  "items": [ { "...KnowledgeDocumentItem..." } ],
  "total": 42,
  "page": 1,
  "page_size": 20
}
```

---

### 1.3 Re-index Document — `POST /api/v1/ai/documents/{document_id}/reindex`
- **Auth / RBAC**: Same mutation RBAC as Upload on the document's `(scope_type, scope_id)`.
- **Guards**:
  - Document missing → `404 Not Found`
  - `status IN ('PENDING', 'INDEXING')` → `409 Conflict` (`"این سند در حال حاضر در صف یا در حال ایندکس است."`)
- **Side Effects**: Resets `status = PENDING`, `error_message = null`, dispatches `index_knowledge_document_task` (`metadata.bulk`).
- **Response (`202 Accepted`)**: Updated `KnowledgeDocumentItem`.

---

### 1.4 Delete Document — `DELETE /api/v1/ai/documents/{document_id}`
- **Auth / RBAC**: Same mutation RBAC as Upload on the document's `(scope_type, scope_id)`.
- **Side Effects**:
  - Deletes `knowledge_documents` row (cascading `knowledge_document_chunks`)
  - Removes stored file from `KNOWLEDGE_STORAGE_DIR` (safe if already missing)
  - Inserts `AuditLog` (`action = "DELETE_KNOWLEDGE_DOCUMENT"`, `entity_type = KNOWLEDGE_DOCUMENT`, `entity_id = document_id`)
- **Response (`204 No Content`)**

---

## 2. Updated AI Copilot Endpoint (`POST /api/v1/ai/ask`)

- **Request**: Unchanged (`question`, `database`, `top_k`).
- **Response (`200 OK`)**: `sources` now returns typed citations:
  - Table citation (`source_type: "TABLE"`):
    ```json
    {
      "source_type": "TABLE",
      "table_id": "uuid",
      "database_name": "core_db",
      "schema_name": "public",
      "table_name": "orders",
      "relevance_score": 0.89
    }
    ```
  - Document citation (`source_type: "DOCUMENT"`):
    ```json
    {
      "source_type": "DOCUMENT",
      "document_id": "uuid",
      "document_title": "راهنمای مدل داده فروش",
      "filename": "sales_guide.pdf",
      "page_number": 4,
      "relevance_score": 0.84
    }
    ```

---

## 3. Updated AI Description Generation (`POST /api/v1/tables/{table_id}/generate-ai-descriptions`)

- **Request Body** (optional JSON body, backward-compatible if omitted):
  ```json
  {
    "use_knowledge_docs": true
  }
  ```
- **Behavior**:
  - Persists `use_knowledge_docs` in `AsyncJob.params_jsonb` (or task argument).
  - When `use_knowledge_docs=true`, worker retrieves top 3–5 relevant `READY` chunks from `knowledge_document_chunks` scoped to the table's `connection_id` (`DATABASE`), `schema_id` (`SCHEMA`), `category_id` (`CATEGORY` + ancestors), or `GLOBAL`, filtered by the requesting user's `VIEW_METADATA` RBAC, and injects them as `Business Context` in the Ollama prompt.
  - When `use_knowledge_docs=false`, skips knowledge retrieval and injects no document chunks.

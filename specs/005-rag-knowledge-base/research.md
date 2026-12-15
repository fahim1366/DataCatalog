# Research: Project Document Knowledge Base & Grounded RAG

**Feature**: `005-rag-knowledge-base` | **Date**: 2026-12-13

## 1. Document Text Extraction (PDF, DOCX, MD, TXT)

- **Decision**: Use `pypdf` (pure Python, lightweight, page-level text extraction via `PdfReader(path).pages`) for `.pdf` files, `python-docx` (`Document(path)`) for `.docx` files (iterating paragraphs and tables), and UTF-8 (with `utf-8-sig` / fallback `cp1256` or `latin-1` detection) file reads for `.md` and `.txt`.
- **Rationale**:
  - `pypdf` is pure Python (no C++ compilation or native system dependencies in Docker), actively maintained, and exposes per-page text (`enumerate(reader.pages, start=1)`) so `page_number` is preserved accurately for PDF citations.
  - `python-docx` is the standard library for `.docx` extraction and handles both paragraphs and embedded tables (common in data dictionaries).
  - Neither requires heavy OCR/Poppler/Tesseract binaries; scanned image-only PDFs with zero extractable text are detected cleanly and marked `FAILED` with a Persian error message (`"متن قابل استخراجی در فایل یافت نشد."`), matching the spec.
- **Alternatives considered**:
  - `pymupdf` (`fitz`): Faster on huge PDFs, but introduces native C binary dependencies and AGPL licensing considerations.
  - `unstructured`: Too heavy (~1GB+ dependencies) for the 20 MB `.pdf/.docx/.md/.txt` scope.

## 2. Bilingual Persian/English Chunking Strategy

- **Decision**: Normalize Persian characters (matching PostgreSQL `normalize_persian_text`: Arabic Yeh `ي`/Alef Maksura `ى` → Persian `ی`, Arabic Kaf `ك` → `ک`, ZWNJ → space, strip diacritics, collapse whitespace) and split text into overlapping chunks of ~600 tokens (~2,400 characters or ~450–600 whitespace/word-piece tokens) with ~100-token overlap, respecting page boundaries when tracking `page_number` for PDFs.
- **Rationale**:
  - Word/token-aware splitting (using regex word/punctuation tokenization `[\w\u0600-\u06FF]+` or character-budgeted sentence/paragraph boundaries targeting ~600 tokens with 100-token overlap) works deterministically offline without downloading HuggingFace tokenizers at runtime.
  - For PDFs, extracting page-by-page allows tagging each chunk with the starting `page_number` where its text originates (and carrying overlap cleanly).
- **Alternatives considered**:
  - `tiktoken` or `transformers` tokenizer: Requires network download or extra wheel dependencies and is unnecessary when `bge-m3` handles up to 8192 tokens and ~600-token chunks are well within its window.

## 3. Vector Storage, `pgvector` HNSW & Bilingual FTS

- **Decision**: Follow the exact pattern established in `014_embeddings_audit_default_and_jobs.py` and `016_effective_desc_and_bilingual_search.py`:
  - Check `pg_available_extensions` for `vector`. If present, `embedding_vec vector(1024) NULL` with an HNSW cosine index (`vector_cosine_ops`, `m=16, ef_construction=64`); otherwise `embedding_vec TEXT NULL` fallback.
  - Always persist `embedding_jsonb JSONB NOT NULL DEFAULT '[]'::jsonb` so cosine similarity works even without `pgvector`.
  - Persist `search_vector` as a `TSVECTOR GENERATED ALWAYS AS (...) STORED` column combining `to_tsvector('simple', normalize_persian_text(content_text))` and `to_tsvector('english', content_text)` with a GIN index.
- **Rationale**: Ensures zero-downtime compatibility across environments with or without `pgvector` installed, while delivering fast bilingual Persian/English full-text ranking (`ts_rank`) + HNSW cosine search in production PostgreSQL.
- **Alternatives considered**:
  - External vector DB (Qdrant/Milvus): Rejected to avoid operational sprawl and to enable atomic SQL-pushed RBAC `EXISTS` filtering in the same PostgreSQL query.

## 4. Zero-Trust SQL-Pushed RBAC & `GLOBAL` Scope

- **Decision**:
  - Add `KNOWLEDGE_DOCUMENT` to `EntityType` (`entity_type_enum`) via `ALTER TYPE entity_type_enum ADD VALUE IF NOT EXISTS 'KNOWLEDGE_DOCUMENT'` inside `op.get_context().autocommit_block()` in migration `018_rag_knowledge_base.py`.
  - Mutations (`upload`, `reindex`, `delete`):
    - `GLOBAL`: `user_ctx.is_superadmin` only.
    - `DATABASE` / `SCHEMA` / `CATEGORY`: `user_ctx.is_superadmin` OR centralized RBAC check verifying `EDIT_DESCRIPTION` or `MANAGE_CONNECTIONS` with `ALLOW` and no `DENY` on the target scope (including `category_closure` ancestors for `CATEGORY` and parent `DATABASE` for `SCHEMA`).
  - Reads (`GET /api/v1/ai/documents` and RAG retrieval in `ask_catalog` & `generate_ai_descriptions_task`):
    - `GLOBAL` documents are visible to all authenticated users.
    - `DATABASE`, `SCHEMA`, and `CATEGORY` documents are filtered at SQL query level using `VIEW_METADATA` `EXISTS` subqueries with `DENY`-overrides-`ALLOW` precedence (including `category_closure` for `CATEGORY` and parent `DATABASE` for `SCHEMA`).
- **Rationale**: Prevents any restricted project document or chunk from ever entering application memory, LLM prompts, or API responses for unauthorized users.

## 5. Celery Routing & Concurrency Control

- **Decision**: Route `index_knowledge_document_task` to the existing `metadata.bulk` queue (configured in `backend/src/core/celery_app.py`) and guard per-document indexing with a Redis distributed lock `lock:knowledge_doc:{document_id}` (TTL 600s). Reject `POST /api/v1/ai/documents/{id}/reindex` with `409 Conflict` when status is `PENDING` or `INDEXING`.
- **Rationale**: Matches Constitution Principle VI (no blocking heavy operations in FastAPI, Redis distributed locking) and prevents concurrent chunk-replacement race conditions.

## 6. Storage Configuration

- **Decision**: Add `KNOWLEDGE_STORAGE_DIR: str = "/var/lib/datacatalog/knowledge"` to `Settings` in `backend/src/core/config.py`, saving files under `{KNOWLEDGE_STORAGE_DIR}/{document_id}/{sanitized_filename}` (or `{sha256}_{ext}`).
- **Rationale**: Mirrors `EXPORT_STORAGE_DIR` in `config.py` and isolates stored files per document ID to prevent filename collisions or path traversal.

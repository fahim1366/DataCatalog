# Data Model & Alembic Migration Plan: `003-enterprise-hardening-scale`

**Date**: 2026-12-13  
**Database**: PostgreSQL 16+ (`pgvector`, `pg_trgm`, `uuid-ossp`, `btree_gist`)

---

## 1. Alembic Linear Revision Chain Cleanup

### 1.1 File Renames (Preserving `revision` & `down_revision` IDs)
To eliminate duplicate numeric prefixes without breaking existing `alembic_version` state in deployed databases, rename files in `backend/alembic/versions/` as follows:

| Current Filename | New Filename | Preserved `revision` | Preserved `down_revision` |
|---|---|---|---|
| `004_add_category_status.py` | `004_add_category_status.py` | `004_add_category_status` | `003_groups_and_user_access` |
| `005_admin_governance_upgrade.py` | `005_admin_governance_upgrade.py` | `005_admin_governance_upgrade` | `004_add_category_status` |
| `006_perm_integrity_partitions.py` | `006_perm_integrity_partitions.py` | `006_perm_integrity_partitions` | `005_admin_governance_upgrade` |
| `004_phase2_sync_and_stats.py` | `007_phase2_sync_and_stats.py` | `004_phase2_sync_and_stats` | `006_perm_integrity_partitions` |
| `005_db_objects_indexes_routines.py` | `008_db_objects_indexes_routines.py` | `005_db_objects_indexes_routines` | `004_phase2_sync_and_stats` |
| `006_add_manage_db_users_permission.py` | `009_add_manage_db_users_permission.py` | `006_add_manage_db_users_perm` | `005_db_objects_indexes_routines` |
| `007_add_collation_fields.py` | `010_add_collation_fields.py` | `007_add_collation_fields` | `006_add_manage_db_users_perm` |
| `008_sync_job_priority_and_cancel.py` | `011_sync_job_priority_and_cancel.py` | `008_sync_job_priority_and_cancel` | `007_add_collation_fields` |
| `009_add_fk_target_columns.py` | `012_add_fk_target_columns.py` | `009_add_fk_target_columns` | `008_sync_job_priority_and_cancel` |
| `010_add_ai_suggested_descriptions.py` | `013_add_ai_suggested_descriptions.py` | `010_add_ai_suggestions` | `009_add_fk_target_columns` |

---

## 2. New Alembic Migrations (`014_` – `016_`)

### Migration `014_embeddings_audit_default_and_jobs.py`
- **`revision`**: `'014_embeddings_audit_default_and_jobs'`
- **`down_revision`**: `'010_add_ai_suggestions'`
- **Operations**:
  1. **Extension & `catalog_table_embeddings` (FR-010)**:
     - `CREATE EXTENSION IF NOT EXISTS vector;`
     - Create `catalog_table_embeddings` (using `CREATE TABLE IF NOT EXISTS` for idempotency on upgraded DBs where `create_all` previously ran):
       - `table_id UUID PRIMARY KEY REFERENCES catalog_tables(id) ON DELETE CASCADE`
       - `content_hash VARCHAR(64) NOT NULL`
       - `document_text TEXT NOT NULL`
       - `embedding_jsonb JSONB NOT NULL DEFAULT '[]'::jsonb`
       - `embedding_vec vector(1024) NULL`
       - `model_name VARCHAR(100) NOT NULL`
       - `updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()`
     - If `embedding_vec` already exists as untyped `vector`, alter type to `vector(1024)` (`USING embedding_vec::vector(1024)` if non-null/valid, or drop & recreate column if untyped).
     - `CREATE INDEX IF NOT EXISTS idx_catalog_table_embeddings_vec_hnsw ON catalog_table_embeddings USING hnsw (embedding_vec vector_cosine_ops) WITH (m = 16, ef_construction = 64);`
  2. **`audit_logs` `DEFAULT` Partition & 2028 Monthly Partitions (FR-008)**:
     - `CREATE TABLE IF NOT EXISTS audit_logs_default PARTITION OF audit_logs DEFAULT;`
     - Pre-create `audit_logs_y2028m01` through `audit_logs_y2028m12` for `2028-01-01`..`2029-01-01`.
  3. **`async_jobs` Table (FR-012, FR-013)**:
     - Create `async_job_type_enum` (`'CATALOG_EXPORT'`, `'AI_DESCRIPTION_GEN'`)
     - Create `async_job_status_enum` (`'PENDING'`, `'RUNNING'`, `'COMPLETED'`, `'FAILED'`, `'EXPIRED'`)
     - Create `async_jobs` table:
       - `id UUID PRIMARY KEY DEFAULT uuid_generate_v4()`
       - `job_type async_job_type_enum NOT NULL`
       - `status async_job_status_enum NOT NULL DEFAULT 'PENDING'`
       - `created_by_user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE`
       - `target_id UUID NULL` (e.g., `table_id` for AI description job)
       - `params_json JSONB NOT NULL DEFAULT '{}'::jsonb`
       - `progress_current INTEGER NOT NULL DEFAULT 0`
       - `progress_total INTEGER NOT NULL DEFAULT 0`
       - `result_path VARCHAR(512) NULL`
       - `result_meta_json JSONB NULL`
       - `error_message TEXT NULL`
       - `expires_at TIMESTAMPTZ NULL`
       - `created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()`
       - `updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()`
     - Indexes:
       - `idx_async_jobs_user_created` on `(created_by_user_id, created_at DESC)`
       - `idx_async_jobs_status_expires` on `(status, expires_at)` WHERE `status = 'COMPLETED'`
- **Downgrade**: Drop `async_jobs`, enums, `audit_logs_default`, 2028 partitions, `idx_catalog_table_embeddings_vec_hnsw`, and `catalog_table_embeddings`.

---

### Migration `015_category_closure_table.py`
- **`revision`**: `'015_category_closure_table'`
- **`down_revision`**: `'014_embeddings_audit_default_and_jobs'`
- **Operations (FR-009)**:
  1. Create `category_closure`:
     - `ancestor_id UUID NOT NULL REFERENCES categories(id) ON DELETE CASCADE`
     - `descendant_id UUID NOT NULL REFERENCES categories(id) ON DELETE CASCADE`
     - `depth INTEGER NOT NULL CHECK (depth >= 0)`
     - `PRIMARY KEY (ancestor_id, descendant_id)`
  2. Create covering indexes:
     - `idx_category_closure_descendant_ancestor` on `(descendant_id, ancestor_id)`
     - `idx_category_closure_ancestor_depth` on `(ancestor_id, depth, descendant_id)`
  3. **Backfill existing categories**:
     ```sql
     WITH RECURSIVE tree AS (
         SELECT id AS ancestor_id, id AS descendant_id, 0 AS depth
         FROM categories
         UNION ALL
         SELECT t.ancestor_id, c.id AS descendant_id, t.depth + 1
         FROM categories c
         JOIN tree t ON c.parent_id = t.descendant_id
     )
     INSERT INTO category_closure (ancestor_id, descendant_id, depth)
     SELECT ancestor_id, descendant_id, depth FROM tree
     ON CONFLICT (ancestor_id, descendant_id) DO NOTHING;
     ```
- **Downgrade**: Drop `category_closure`.

---

### Migration `016_effective_desc_and_bilingual_search.py`
- **`revision`**: `'016_effective_desc_and_bilingual_search'`
- **`down_revision`**: `'015_category_closure_table'`
- **Operations (FR-007, FR-011)**:
  1. Create `IMMUTABLE` Persian normalization function:
     ```sql
     CREATE OR REPLACE FUNCTION normalize_persian_text(input_text TEXT)
     RETURNS TEXT
     LANGUAGE sql
     IMMUTABLE
     PARALLEL SAFE
     AS $$
         SELECT regexp_replace(
             regexp_replace(
                 translate(
                     coalesce(input_text, ''),
                     chr(1610) || chr(1609) || chr(1603) || chr(8204), -- ي ى ك ZWNJ
                     chr(1740) || chr(1740) || chr(1705) || ' '        -- ی ی ک space
                 ),
                 '[\u064B-\u065F\u0670]', '', 'g'
             ),
             '\s+', ' ', 'g'
         );
     $$;
     ```
  2. **Rebuild `effective_description` (`APPROVED_FIRST`)**:
     - On `catalog_tables` and `catalog_columns`: drop `effective_description` and re-add as:
       ```sql
       ALTER TABLE catalog_tables
         DROP COLUMN effective_description,
         ADD COLUMN effective_description TEXT GENERATED ALWAYS AS (
           COALESCE(NULLIF(approved_description, ''), NULLIF(source_description, ''), NULLIF(ai_suggested_description, ''))
         ) STORED;
       ```
       (Same for `catalog_columns`.)
  3. **Rebuild bilingual `search_vector` & `pg_trgm` indexes**:
     - Drop `idx_tables_search_vector_gin`, `idx_columns_search_vector_gin`.
     - Drop & re-add `catalog_tables.search_vector` as `TSVECTOR GENERATED ALWAYS AS (...) STORED`:
       ```sql
       setweight(to_tsvector('simple', normalize_persian_text(coalesce(name, ''))), 'A') ||
       setweight(to_tsvector('english', coalesce(name, '')), 'A') ||
       setweight(to_tsvector('simple', normalize_persian_text(
         coalesce(approved_description, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(ai_suggested_description, '') || ' ' || coalesce(owner, '')
       )), 'B') ||
       setweight(to_tsvector('english',
         coalesce(approved_description, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(ai_suggested_description, '') || ' ' || coalesce(owner, '')
       ), 'B')
       ```
     - Drop & re-add `catalog_columns.search_vector` as `TSVECTOR GENERATED ALWAYS AS (...) STORED`:
       ```sql
       setweight(to_tsvector('simple', normalize_persian_text(coalesce(name, ''))), 'A') ||
       setweight(to_tsvector('english', coalesce(name, '')), 'A') ||
       setweight(to_tsvector('simple', normalize_persian_text(
         coalesce(data_type, '') || ' ' || coalesce(approved_description, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(ai_suggested_description, '')
       )), 'B') ||
       setweight(to_tsvector('english',
         coalesce(data_type, '') || ' ' || coalesce(approved_description, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(ai_suggested_description, '')
       ), 'B')
       ```
     - Recreate GIN indexes:
       - `CREATE INDEX idx_tables_search_vector_gin ON catalog_tables USING GIN (search_vector);`
       - `CREATE INDEX idx_columns_search_vector_gin ON catalog_columns USING GIN (search_vector);`
       - `CREATE INDEX idx_tables_text_trgm_gin ON catalog_tables USING GIN ((normalize_persian_text(coalesce(name, '') || ' ' || coalesce(approved_description, '') || ' ' || coalesce(source_description, ''))) gin_trgm_ops);`
       - `CREATE INDEX idx_columns_text_trgm_gin ON catalog_columns USING GIN ((normalize_persian_text(coalesce(name, '') || ' ' || coalesce(approved_description, '') || ' ' || coalesce(source_description, ''))) gin_trgm_ops);`
- **Downgrade**: Restore prior `effective_description` (`source_description` first) and `'english'`-only `search_vector`, drop `idx_*_text_trgm_gin`, drop `normalize_persian_text`.

---

## 3. SQLAlchemy Model Updates

1. **`backend/src/models/rbac.py`**: Add `CategoryClosure(Base)` (`__tablename__ = "category_closure"`).
2. **`backend/src/models/async_jobs.py`** (new): `AsyncJobType`, `AsyncJobStatus`, `AsyncJob(Base)`.
3. **`backend/src/models/ai_embeddings.py`**: Add `embedding_vec` mapped column (`Vector(1024)` via `pgvector.sqlalchemy.Vector` or custom SQLAlchemy `UserDefinedType` if `pgvector` Python package is not installed) and HNSW index metadata.
4. **`backend/src/models/catalog.py`**: Update `Computed(...)` definitions on `CatalogTable.effective_description`, `CatalogColumn.effective_description`, `CatalogTable.search_vector`, `CatalogColumn.search_vector` to match Migration `016`.
5. **`backend/src/services/rbac/category_service.py`**:
   - On `create_category`: insert `(new.id, new.id, 0)` + copy all `(a.ancestor_id, new.id, a.depth + 1)` from `parent_id` in same transaction.
   - On `reparent_category(category_id, new_parent_id)`: reject cycles (check `category_id` is not an ancestor of `new_parent_id`), delete old ancestor links where `descendant` is in subtree and `ancestor` is outside subtree, then insert cross-product of `new_parent_id`'s ancestors × `category_id`'s descendants with `depth = a.depth + 1 + d.depth`.
   - On `delete_category`: `ON DELETE CASCADE` on `category_closure` handles cleanup automatically within the transaction.

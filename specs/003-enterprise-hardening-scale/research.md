# Phase 0 Research: Enterprise Hardening, Zero-Trust RBAC, and 800-DB Scale Refactoring

**Feature**: `003-enterprise-hardening-scale`  
**Date**: 2026-12-13  
**Status**: Complete (All Technical Unknowns Resolved)

---

## 1. Alembic Linear Chain & Duplicate Prefix Resolution

- **Decision**: Rename the 10 migration files from `004_...` onward to unique sequential numeric prefixes (`004_` through `013_`), while **preserving the internal `revision` and `down_revision` string identifiers** of all 13 existing migrations, and append new migrations starting at `014_`.
- **Rationale**: Inspection of `backend/alembic/versions/` shows 13 files whose `revision` / `down_revision` pointers already form a single linear chain (`001_users_and_rbac` → … → `010_add_ai_suggestions`), but filenames have duplicate numeric prefixes (`004_add_category_status.py` & `004_phase2_sync_and_stats.py`, `005_admin_governance_upgrade.py` & `005_db_objects_indexes_routines.py`, `006_perm_integrity_partitions.py` & `006_add_manage_db_users_permission.py`). Because Alembic records `revision` strings (not filenames) in the `alembic_version` table, renaming filenames to `004_`–`013_` resolves duplicate prefixes cleanly without breaking existing databases.
- **Alternatives Considered**: Rewriting `revision` IDs inside existing files — rejected because any already-migrated PostgreSQL instance would fail `alembic upgrade head` with `Can't locate revision identified by ...`.

---

## 2. Removal of Runtime `Base.metadata.create_all` & `catalog_table_embeddings` Migration

- **Decision**: Remove `ensure_ai_embeddings_schema(engine)` and all `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` statements from `backend/src/main.py` (`lifespan`) and `backend/src/core/database.py`. Manage `pgvector` extension, `catalog_table_embeddings` with typed `embedding_vec vector(1024)`, and HNSW index `idx_catalog_table_embeddings_vec_hnsw` exclusively in Alembic migration `014_`.
- **Rationale**: `OLLAMA_EMBED_MODEL` defaults to `"bge-m3"` (`backend/src/core/config.py:40`), which produces 1024-dimension embeddings. Previously, `ensure_ai_embeddings_schema` created an untyped `vector` column at runtime, causing HNSW index creation to silently fail (`pgvector` requires fixed dimensions for HNSW indexes). Typed `vector(1024)` in Alembic enables true database-level ANN indexing and satisfies Constitution VI.
- **Alternatives Considered**: Keeping `create_all` behind a dev flag — rejected by Constitution VI ("Runtime `Base.metadata.create_all()` is strictly forbidden").

---

## 3. `category_closure` Table vs. Correlated `WITH RECURSIVE` CTEs

- **Decision**: Create `category_closure (ancestor_id, descendant_id, depth)` with composite PK `(ancestor_id, descendant_id)` and covering indexes `(descendant_id, ancestor_id)` and `(ancestor_id, descendant_id)`. Backfill all existing categories (including self-links `depth = 0`) in Alembic migration `015_`, and maintain `category_closure` synchronously in `CategoryService` within the same `AsyncSession` transaction on `create_category`, `reparent_category` (update `parent_id`), and `delete_category`.
- **Rationale**: `build_table_rbac_filter` in `backend/src/api/dependencies/rbac.py` currently executes **three** correlated `WITH RECURSIVE cat_tree` CTEs per query (ALLOW, DENY, and PII-restriction branches). At 160,000 tables, correlated recursive CTEs degrade to O(N × depth) scans. Replacing them with a direct `EXISTS (SELECT 1 FROM category_closure cc ... WHERE cc.ancestor_id = permission_rules.resource_id AND cc.descendant_id = category_assignments.category_id)` turns hierarchy checks into O(1) B-Tree index lookups, achieving <100ms p95.
- **Alternatives Considered**: PostgreSQL triggers on `categories` — rejected per Spec Clarification (2026-12-13) in favor of explicit transactional maintenance in `CategoryService` for testability and visibility.

---

## 4. `audit_logs` `DEFAULT` Partition (2028+ Continuity)

- **Decision**: Add `CREATE TABLE IF NOT EXISTS audit_logs_default PARTITION OF audit_logs DEFAULT;` in Alembic migration `014_` alongside pre-created 2028 monthly partitions (`audit_logs_y2028m01`..`audit_logs_y2028m12`).
- **Rationale**: Currently `006_perm_integrity_partitions.py` only pre-creates partitions through `2027-12`. Any audit log with `created_at >= 2028-01-01T00:00:00Z` would fail with `ERROR: no partition of relation "audit_logs" found for row`. A `DEFAULT` partition guarantees zero-downtime audit continuity regardless of date.
- **Alternatives Considered**: Runtime `CREATE TABLE ... PARTITION OF` — rejected because DDL in request transactions causes lock contention and violates Alembic-only DDL discipline.

---

## 5. `effective_description` (`APPROVED_FIRST`) & Bilingual Persian/English `search_vector`

- **Decision**:
  1. Alter `effective_description` generated columns on `catalog_tables` and `catalog_columns` to:
     ```sql
     COALESCE(NULLIF(approved_description, ''), NULLIF(source_description, ''), NULLIF(ai_suggested_description, ''))
     ```
     (`APPROVED_FIRST`: human-approved > source-extracted > AI-suggested).
  2. Create an `IMMUTABLE` PostgreSQL SQL function `normalize_persian_text(text)` that normalizes Arabic Yeh `ي` (`\u064a`) and Alef Maksura `ى` (`\u0649`) → Persian Yeh `ی` (`\u06cc`), Arabic Kaf `ك` (`\u0643`) → Persian Kaf `ک` (`\u06a9`), removes Arabic diacritics (`\u064b`–`\u065f`), and replaces ZWNJ (`\u200c`) with space `' '`.
  3. Alter `search_vector` generated columns on `catalog_tables` and `catalog_columns` to combine:
     ```sql
     setweight(to_tsvector('simple', normalize_persian_text(coalesce(name, ''))), 'A') ||
     setweight(to_tsvector('english', coalesce(name, '')), 'A') ||
     setweight(to_tsvector('simple', normalize_persian_text(coalesce(approved_description, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(ai_suggested_description, ''))), 'B') ||
     setweight(to_tsvector('english', coalesce(approved_description, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(ai_suggested_description, '')), 'B')
     ```
  4. Add `GIN` `gin_trgm_ops` indexes on normalized `approved_description` / `source_description` (or normalized concatenation expression) in addition to `name` so partial/fuzzy Persian and English substring queries use indexes.
  5. Apply the identical Python normalization helper `normalize_persian_text()` to incoming search queries in `SearchService.search()` and `RagService.ask_catalog()`, querying with `plainto_tsquery('simple', normalized) || plainto_tsquery('english', clean_query)`.
- **Rationale**: PostgreSQL requires generated column expressions to be `IMMUTABLE`. Wrapping `regexp_replace` / `translate` in an `IMMUTABLE` SQL function allows `GENERATED ALWAYS AS (...) STORED` to stay automatic and zero-trigger while supporting bilingual Persian + English tokenization and `pg_trgm` fuzzy matching.
- **Alternatives Considered**: `BEFORE INSERT OR UPDATE` trigger — unnecessary overhead when an `IMMUTABLE` SQL function works directly with `GENERATED ALWAYS AS ... STORED`.

---

## 6. Centralized RBAC & SSRF Validation

- **Decision**:
  1. Remove all local permission helpers (`require_manage_users`, `require_manage_roles`, `require_view_audit_logs_permission`, `require_manage_tags_permission`, `require_reports_permission`) and all hardcoded role-name checks (`auth.py:resolve_effective_permissions`, `groups.py` `is_superadmin`-only checks).
  2. Standardize every endpoint on `require_permission(PermissionAction.<ACTION>)` (which uses `user_rule_matches(user_ctx)` across `user_id`, `group_id`, `role_id` with `DENY`-overrides-`ALLOW` precedence) and `build_table_rbac_filter(user_ctx, PermissionAction.VIEW_METADATA)` for table/routine/version/statistics/drift/change-log queries.
  3. Unify `auth.py:resolve_effective_permissions` to query `PermissionRule` via `user_rule_matches(user_ctx)` with `DENY` precedence (and `is_superadmin` returning all actions), removing all string-matching on role names (`"STEWARD"`, `"ANALYST"`, `"ADMIN"`).
  4. Centralize `_validate_target_host(host: str)` in `backend/src/core/ssrf.py` and invoke it in `create_connection`, `update_connection`, `discover_databases`, `test_unsaved_connection`, `test_connection_ping`, `trigger_connection_sync`, and `get_database_users`. Allow RFC 1918 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), and block loopback (`127.0.0.0/8`, `::1`, `localhost`), link-local (`169.254.0.0/16`, `fe80::/10`, including `169.254.169.254`), unspecified (`0.0.0.0/8`, `::`), multicast, `::ffff:` IPv4-mapped equivalents (unwrapping `ip.ipv4_mapped` before checking), and unresolvable/invalid hosts.
  5. Strengthen `validate_production_security` in `backend/src/core/config.py` to also reject weak/default `DATABASE_URL` passwords (`12345678`, `postgres`) and non-64-hex `CATALOG_MASTER_KEK` in production.
- **Rationale**: Eliminates privilege escalation, IDOR, inconsistent group/user rule evaluation, and SSRF vectors across all API entrypoints.

---

## 7. Distributed Redis Locks (`SET NX EX`) & Async Celery Jobs

- **Decision**:
  1. **Redis Distributed Lock (`backend/src/core/redis_lock.py`)**: Use `redis.asyncio` (and sync `redis.Redis` for Celery workers) with `SET key token NX EX ttl_seconds` to acquire and an atomic Lua script (`if redis.call("get", KEYS[1]) == ARGV[1] then return redis.call("del", KEYS[1]) else return 0 end`) to release only if owned. Replace `_recovering_job_ids` in `sync_jobs.py` with `lock:sync_recovery:{job_id}` (TTL 300s).
  2. **Remove `asyncio.create_task` Fallback**: Remove all `asyncio.create_task(execute_metadata_sync(...))` fallbacks from `connections.py` and `sync_jobs.py`. If Celery broker is unavailable, return `503 Service Unavailable` with Persian error message rather than running heavy extraction in-process on FastAPI web workers.
  3. **Async Jobs Table (`async_jobs`)**: Persist job metadata (`id`, `job_type` [`CATALOG_EXPORT` | `AI_DESCRIPTION_GEN`], `status` [`PENDING` | `RUNNING` | `COMPLETED` | `FAILED`], `created_by_user_id`, `params_json`, `progress_current`, `progress_total`, `result_path`, `result_meta_json`, `error_message`, `expires_at`, `created_at`, `updated_at`) in PostgreSQL so status/download survive worker restarts and enforce `created_by_user_id == user_ctx.user_id` ownership.
  4. **Streaming Export (`GET /reports/export`)**: Return `202 Accepted` with `{job_id, status, poll_url}`. Celery task on `metadata.bulk` streams DB rows via `session.stream(...)` (`yield_per(1000)`) filtered by `build_table_rbac_filter` into `openpyxl.Workbook(write_only=True)` (or streaming CSV with UTF-8 BOM) to a shared volume path (`/var/lib/datacatalog/exports/{job_id}.{ext}`, configurable via `EXPORT_STORAGE_DIR`) with `expires_at = now + 24h`. Periodic Celery beat task `cleanup_expired_exports` deletes expired files and marks records expired.
  5. **Async AI Descriptions (`POST /tables/{table_id}/generate-ai-descriptions`)**: Return `202 Accepted` with `{job_id, status, poll_url}`. Celery task on `metadata.fast` acquires Redis lock `lock:ai_desc:{table_id}` (TTL 600s), processes column batches (batch size 5) with bounded concurrency (`asyncio.Semaphore(3)`), persists partial/final suggestions to `CatalogTable` and `CatalogColumn`, and writes `GENERATE_AI_DESCRIPTIONS` `AuditLog` in the same transaction.
  6. **Keyset-Paginated Trees**: Replace `GET /tables/tree/physical` and `GET /categories/tree` with lazy-loaded keyset pagination (`parent_id`, `node_type`, `cursor` base64-encoded `(sort_key, id)`, `limit` default 50 max 200) returning `{items, next_cursor, has_more}` for one hierarchy level per request.
- **Rationale**: Prevents OOM crashes, web-worker timeouts, and split-brain job recovery at 800 DBs / 160k tables / 5M columns.

---

## 8. Frontend & Kubernetes Probes

- **Decision**:
  1. Refactor `UserManagementComponent` and `RoleManagementComponent` to server-side pagination (`page`, `pageSize`, `search`) and RxJS `switchMap`/`forkJoin` pipelines with `takeUntilDestroyed` (zero nested `.subscribe()`).
  2. Translate all remaining English strings in `table-virtual-scroll.component.html` to consistent Persian RTL.
  3. Create `frontend/src/environments/environment.ts` (`production: false`) and `environment.prod.ts` (`production: true`), configure `fileReplacements` in `angular.json`, and gate demo login credentials/buttons in `LoginComponent` behind `!environment.production`.
  4. Add unauthenticated `GET /health/live` (returns `200 {"status": "alive"}` with zero external I/O) and `GET /health/ready` (checks PostgreSQL `SELECT 1` and Redis `PING`; returns `200` if both healthy, `503` if either fails).
- **Rationale**: Meets Kubernetes zero-downtime rollout standards, eliminates browser memory spikes, and removes production credential exposure.

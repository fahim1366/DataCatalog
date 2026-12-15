---

description: "Actionable, dependency-ordered Red-Green TDD task list for 003-enterprise-hardening-scale"
---

# Tasks: Enterprise Hardening, Zero-Trust RBAC, and 800-DB Scale Refactoring (Phase 3)

**Input**: Design documents from `/specs/003-enterprise-hardening-scale/`  
**Prerequisites**: [plan.md](./plan.md), [spec.md](./spec.md), [data-model.md](./data-model.md), [contracts/](./contracts/), [quickstart.md](./quickstart.md)

**TDD Mandate**: EVERY task below explicitly starts with **Step A (Red)** — writing and running a failing `pytest` or `Vitest` test against real PostgreSQL (`backend/tests/conftest.py`) or Angular TestBed proving the vulnerability, missing contract, or scale bottleneck — followed by **Step B (Green)** — implementing the fix and verifying the test passes.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: User story mapping (`[US1]`, `[US2]`, `[US3]`, `[US4]`) — omitted in Setup, Foundational, and Polish phases
- All source files MUST be UTF-8 without BOM; all user-facing messages MUST be Persian RTL.

---

## Phase 1: Setup & Configuration Hardening

**Purpose**: Fail-fast production secret validation, export storage config, and Angular production environment wiring.

- [X] T001 **Step A (Red)**: Write failing `pytest` in `backend/tests/security/test_003_config_secrets.py` asserting `Settings` raises `ValueError` when `ENVIRONMENT=production` with default `SECRET_KEY`, `JWT_SECRET_KEY`, or `ENVELOPE_MASTER_KEK` and exposes `EXPORT_STORAGE_DIR`. | **Step B (Green)**: Implement strict production secret validation and `EXPORT_STORAGE_DIR` in `backend/src/core/config.py` and verify `pytest backend/tests/security/test_003_config_secrets.py` passes.
- [X] T002 [P] **Step A (Red)**: Write failing `Vitest` spec in `frontend/src/environments/environment.spec.ts` verifying `environment.production === false` in dev and `environment.production === true` in prod build config. | **Step B (Green)**: Create `frontend/src/environments/environment.ts` and `frontend/src/environments/environment.prod.ts`, configure `fileReplacements` in `frontend/angular.json`, and verify `Vitest` passes.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Linearize Alembic chain, remove runtime DDL, create `014_` schema (`vector(1024)` + HNSW, `audit_logs_default` + 2028 partitions, `async_jobs`), and implement shared SSRF and Redis distributed lock primitives.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete.

- [X] T003 **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_migrations_and_schema.py` scanning `backend/alembic/versions/` and asserting zero duplicate numeric prefixes (`004_`–`013_`) and a single linear `down_revision` chain. | **Step B (Green)**: Rename the 10 migration files in `backend/alembic/versions/` (`004_`–`013_` per `data-model.md` §1.1, preserving internal `revision` and `down_revision` IDs) and verify the prefix uniqueness test passes.
- [X] T004 **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_migrations_and_schema.py` asserting `Base.metadata.create_all`, `ensure_ai_embeddings_schema`, and startup `ALTER TABLE` DDL are absent from `backend/src/main.py` and `backend/src/core/database.py`. | **Step B (Green)**: Remove `create_all`, `ensure_ai_embeddings_schema()`, and startup DDL from `backend/src/main.py` and `backend/src/core/database.py`, and verify `pytest` passes.
- [X] T005 **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_migrations_and_schema.py` running `alembic upgrade head` on an empty PostgreSQL DB, asserting `catalog_table_embeddings.embedding_vec` is typed `vector(1024)` with HNSW index `idx_catalog_table_embeddings_vec_hnsw`, `async_jobs` exists, and inserting an `AuditLog` dated `2028-05-01` succeeds via `audit_logs_default`. | **Step B (Green)**: Create `backend/alembic/versions/014_embeddings_audit_default_and_jobs.py`, add `AsyncJob`/`AsyncJobType`/`AsyncJobStatus` in `backend/src/models/async_jobs.py`, update `CatalogTableEmbedding` in `backend/src/models/ai_embeddings.py`, and verify `pytest` passes.
- [X] T006 [P] **Step A (Red)**: Write failing `pytest` in `backend/tests/security/test_003_ssrf_validation.py` calling `validate_target_host` with loopback (`127.0.0.1`, `::1`), link-local/metadata (`169.254.169.254`, `fe80::1`), unspecified (`0.0.0.0`, `::`), multicast, `::ffff:127.0.0.1`, `localhost`, and unresolvable hosts (expecting `HTTPException(400)`), while allowing RFC 1918 (`10.0.0.5`, `172.16.0.1`, `192.168.1.10`). | **Step B (Green)**: Implement `validate_target_host(host: str)` in `backend/src/core/ssrf.py` per `contracts/health-and-ssrf.md` and verify `pytest` passes.
- [X] T007 [P] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_async_jobs_and_redis_lock.py` testing `acquire_redis_lock` (`SET NX EX`) prevents concurrent acquisition, atomic Lua release only deletes matching token, expired TTL allows re-acquisition, and Redis outage raises `503` (fail-closed). | **Step B (Green)**: Implement `acquire_redis_lock` and `acquire_sync_redis_lock` in `backend/src/core/redis_lock.py` per `contracts/async-jobs-api.md` §1 and verify `pytest` passes.

**Checkpoint**: Foundation ready — user story implementation can now begin in parallel.

---

## Phase 3: User Story 1 - Zero-Trust RBAC & SSRF Protection (Priority: P1) 🎯 MVP

**Goal**: Enforce unified User + Group + Role RBAC with `DENY`-overrides-`ALLOW` precedence across all admin, permission, ingestion, audit, tag, and table/routine metadata endpoints, and enforce SSRF validation on all connection endpoints.

**Independent Test**: Issue requests as users with conflicting User/Group/Role ALLOW and DENY rules against every matrix endpoint and connection endpoint, verifying exact `403`/`404`/`400` rejections and `200` grants without hardcoded role names.

- [X] T008 [P] [US1] **Step A (Red)**: Write failing `pytest` in `backend/tests/security/test_003_rbac_matrix.py` proving `resolve_effective_permissions()` uses hardcoded role names (`"STEWARD"`, `"ANALYST"`, `"ADMIN"`) and ignores `PermissionRule` `DENY` overrides. | **Step B (Green)**: Refactor `resolve_effective_permissions()` in `backend/src/api/v1/auth.py` to query `PermissionRule` via `user_rule_matches(user_ctx)` with `DENY` precedence and remove all hardcoded role-name checks; verify `pytest` passes.
- [X] T009 [P] [US1] **Step A (Red)**: Write failing `pytest` in `backend/tests/security/test_003_rbac_matrix.py` proving a user without `MANAGE_ROLES` can call `POST/DELETE/GET /api/v1/permissions` and `GET /api/v1/roles/*` (`200` instead of `403`). | **Step B (Green)**: Enforce `require_permission(PermissionAction.MANAGE_ROLES)` and transactional `AuditLog` in `backend/src/api/v1/permissions.py` and `backend/src/api/v1/roles.py`, removing local `require_manage_roles`; verify `pytest` passes.
- [X] T010 [P] [US1] **Step A (Red)**: Write failing `pytest` in `backend/tests/security/test_003_rbac_matrix.py` proving unprivileged users access `GET /api/v1/users/*` and custom-role admins with `MANAGE_USERS` are blocked by `is_superadmin`-only checks on `groups.py`. | **Step B (Green)**: Enforce `require_permission(PermissionAction.MANAGE_USERS)` (and `MANAGE_ROLES` on group role/permission endpoints, `is_superadmin` only for setting `is_superadmin=True`) in `backend/src/api/v1/users.py` and `backend/src/api/v1/groups.py`; verify `pytest` passes.
- [X] T011 [P] [US1] **Step A (Red)**: Write failing `pytest` in `backend/tests/security/test_003_rbac_matrix.py` proving Group-level `DENY` is ignored on `GET /api/v1/audit-logs` and User/Group rules are ignored on `POST/PUT/DELETE /api/v1/tags`. | **Step B (Green)**: Replace local wrappers in `backend/src/api/v1/audit_logs.py` and `backend/src/api/v1/tags.py` with centralized `require_permission(VIEW_AUDIT_LOGS)` and `require_permission(MANAGE_TAGS)` using `user_rule_matches`; verify `pytest` passes.
- [X] T012 [P] [US1] **Step A (Red)**: Write failing `pytest` in `backend/tests/security/test_003_rbac_matrix.py` proving a user without `MANAGE_CONNECTIONS` can trigger `POST /api/v1/ingestion/bulk` (`200`/`201` instead of `403`). | **Step B (Green)**: Enforce `require_permission(PermissionAction.MANAGE_CONNECTIONS)` and `AuditLog` in `backend/src/api/v1/ingestion.py`; verify `pytest` passes.
- [X] T013 [P] [US1] **Step A (Red)**: Write failing `pytest` in `backend/tests/security/test_003_rbac_matrix.py` proving a user with a `DENY` rule on a table can read `GET /tables/{id}/versions`, `/versions/compare`, `/statistics`, `/drift`, and `/change-logs`. | **Step B (Green)**: Apply SQL-pushed `build_table_rbac_filter(user_ctx, PermissionAction.VIEW_METADATA)` to `backend/src/api/v1/versions.py`, `statistics.py`, `drift.py`, and `tables.py` (`/change-logs`); verify `pytest` passes.
- [X] T014 [P] [US1] **Step A (Red)**: Write failing `pytest` in `backend/tests/security/test_003_rbac_matrix.py` proving `CatalogRoutine` records in `GET /api/v1/catalog/objects` and `/tables/catalog/objects` leak across denied schemas/connections. | **Step B (Green)**: Push `PermissionRule` (`GLOBAL`, `DATABASE`, `SCHEMA` with `DENY` precedence via `user_rule_matches(user_ctx)`) onto `CatalogRoutine` queries in `backend/src/api/v1/tables.py`; verify `pytest` passes.
- [X] T015 [US1] **Step A (Red)**: Write failing `pytest` in `backend/tests/security/test_003_ssrf_validation.py` proving `POST /api/v1/connections` and `PUT /api/v1/connections/{id}` accept `127.0.0.1`, `169.254.169.254`, `::1`, and `::ffff:127.0.0.1`. | **Step B (Green)**: Call `validate_target_host()` in `create_connection`, `update_connection`, `discover_databases`, `test_unsaved_connection`, `test_connection_ping`, `trigger_connection_sync`, and `get_database_users` in `backend/src/api/v1/connections.py`; verify `pytest` passes.

**Checkpoint**: User Story 1 (Zero-Trust RBAC & SSRF) is complete and independently testable.

---

## Phase 4: User Story 2 - Enterprise-Scale Catalog Navigation, Exports & AI Enrichment (Priority: P1)

**Goal**: Eliminate web-worker blocking, OOM exports, process-local locks, and unpaginated trees by moving exports and AI generation to Celery with Redis distributed locks and converting tree endpoints to keyset pagination.

**Independent Test**: Trigger export and AI jobs (`202 Accepted`), verify owner-only status/download, test Redis lock exclusivity and `503` fail-closed when Celery is offline, and paginate multi-level physical/category trees with `cursor` and `limit <= 200`.

- [X] T016 [P] [US2] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_async_jobs_and_redis_lock.py` proving `_recovering_job_ids` is process-local in-memory and `connections.py`/`sync_jobs.py` fall back to `asyncio.create_task` when Celery is offline. | **Step B (Green)**: Replace `_recovering_job_ids` with `acquire_redis_lock(redis, f"lock:sync_recovery:{job_id}", 300)` and remove `asyncio.create_task` fallbacks (returning `503`) in `backend/src/api/v1/connections.py` and `backend/src/api/v1/sync_jobs.py`; verify `pytest` passes.
- [X] T017 [P] [US2] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_async_jobs_and_redis_lock.py` verifying streaming `write_only=True` XLSX / UTF-8 BOM CSV export honors `build_table_rbac_filter`, handles empty result sets cleanly, and `cleanup_expired_exports_task` expires 24h-old artifacts. | **Step B (Green)**: Implement streaming export generator (`yield_per(1000)`, `openpyxl.Workbook(write_only=True)`, `csv.writer`) in `backend/src/services/reporting/report_service.py` and `generate_catalog_export_task` / `cleanup_expired_exports_task` in `backend/src/services/workers/tasks.py`; verify `pytest` passes.
- [X] T018 [US2] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_async_jobs_and_redis_lock.py` proving `GET /api/v1/reports/export` blocks synchronously with `200` and lacks `/status` and `/download` endpoints. | **Step B (Green)**: Convert `GET /reports/export` to `202 Accepted` (`AsyncJob` + `metadata.bulk`) and implement owner-restricted `GET /reports/export/{job_id}/status` and `GET /reports/export/{job_id}/download` (`403`/`409`/`410`) in `backend/src/api/v1/reports.py`; verify `pytest` passes.
- [X] T019 [P] [US2] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_async_jobs_and_redis_lock.py` proving AI description generation runs sequentially without `Semaphore(3)` or `lock:ai_desc:{table_id}` distributed locking. | **Step B (Green)**: Implement bounded concurrent LLM batching (`asyncio.Semaphore(3)`, batch size 5) in `backend/src/services/ai/ollama_service.py` and `generate_ai_descriptions_task` (with `acquire_sync_redis_lock`, progress updates, zero-column no-op, and `AuditLog`) in `backend/src/services/workers/tasks.py`; verify `pytest` passes.
- [X] T020 [US2] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_async_jobs_and_redis_lock.py` proving `POST /api/v1/tables/{table_id}/generate-ai-descriptions` blocks synchronously instead of returning `202 Accepted` with `job_id`. | **Step B (Green)**: Convert `POST /tables/{table_id}/generate-ai-descriptions` to `202 Accepted` (`AsyncJob` + `metadata.fast`) and add owner-restricted `GET /api/v1/ai/jobs/{job_id}/status` in `backend/src/api/v1/tables.py`; verify `pytest` passes.
- [X] T021 [P] [US2] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_tree_keyset_pagination.py` proving `GET /api/v1/tables/tree/physical` returns an unpaginated full tree instead of `{items, next_cursor, has_more}` for one hierarchy level. | **Step B (Green)**: Refactor `GET /tables/tree/physical` in `backend/src/api/v1/tables.py` to accept `parent_id`, `node_type`, opaque `cursor`, `limit` (`1..200`, default `50`) with keyset `(name, id)` ordering and RBAC filtering per `contracts/tree-pagination-api.md`; verify `pytest` passes.
- [X] T022 [P] [US2] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_tree_keyset_pagination.py` proving `GET /api/v1/categories/tree` returns an unpaginated full tree instead of `{items, next_cursor, has_more}` for one hierarchy level. | **Step B (Green)**: Refactor `GET /categories/tree` in `backend/src/api/v1/categories.py` to accept `parent_id`, `node_type`, opaque `cursor`, `limit` (`1..200`, default `50`), filtering `status == "ACTIVE"` and enforcing RBAC on assigned items; verify `pytest` passes.

**Checkpoint**: User Story 2 (Async Celery Jobs, Redis Locks, Keyset Trees) is complete and independently testable.

---

## Phase 5: User Story 3 - Reliable Schema Migrations, Audit Continuity & Bilingual Search (Priority: P2)

**Goal**: Replace correlated `WITH RECURSIVE` category CTEs with `category_closure` for sub-100ms p95 at 160k tables, fix `effective_description` to `APPROVED_FIRST`, and upgrade `search_vector` + `pg_trgm` for bilingual Persian/English search.

**Independent Test**: Run migrations cleanly, mutate nested categories (create/reparent/delete) verifying `category_closure`, benchmark `build_table_rbac_filter` at 160k tables (<100ms p95), verify `APPROVED_FIRST` precedence, and search Persian (`ي`/`ك`/ZWNJ) and English terms.

- [X] T023 [US3] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_category_closure_and_search.py` testing `category_closure` backfill and synchronous transactional maintenance on `create_category`, `reparent_category` (including cycle rejection), and `delete_category`. | **Step B (Green)**: Create `backend/alembic/versions/015_category_closure_table.py`, add `CategoryClosure` in `backend/src/models/rbac.py`, and implement closure maintenance in `backend/src/services/rbac/category_service.py` per `data-model.md` §2 & §3; verify `pytest` passes.
- [X] T024 [US3] **Step A (Red)**: Write failing `pytest` benchmark in `backend/tests/performance/test_003_rbac_closure_scale.py` seeding 160,000 tables and nested categories and asserting `build_table_rbac_filter` executes in `< 100ms` p95 (proving `WITH RECURSIVE` exceeds threshold). | **Step B (Green)**: Replace all 3 correlated `WITH RECURSIVE` CTEs in `build_table_rbac_filter` (`backend/src/api/dependencies/rbac.py`) with `category_closure` `EXISTS` joins and verify `pytest` benchmark passes `< 100ms` p95.
- [X] T025 [US3] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_category_closure_and_search.py` proving `effective_description` prioritizes `source_description` over `approved_description` and Persian `ي`/`ك`/ZWNJ queries miss `ی`/`ک` rows. | **Step B (Green)**: Create `backend/alembic/versions/016_effective_desc_and_bilingual_search.py` (`normalize_persian_text`, `APPROVED_FIRST`, `simple`+`english` `search_vector`, `pg_trgm` GIN), update `Computed(...)` in `backend/src/models/catalog.py`, and update `backend/src/services/catalog/search_service.py`; verify `pytest` passes.

**Checkpoint**: User Story 3 (Closure Scale, Precedence, Bilingual Search) is complete and independently testable.

---

## Phase 6: User Story 4 - Scalable Admin UI, Localization & Production Readiness (Priority: P2)

**Goal**: Refactor Angular User/Role Management to server-side pagination and flattened RxJS, translate `table-virtual-scroll` to Persian RTL, gate demo credentials behind `!environment.production`, and expose `/health/live` & `/health/ready`.

**Independent Test**: Probe `/health/live` and `/health/ready` under healthy and degraded DB/Redis states; run Vitest specs for UserManagement, RoleManagement, `table-virtual-scroll`, and Login components.

- [X] T026 [P] [US4] **Step A (Red)**: Write failing `pytest` in `backend/tests/integration/test_003_health_probes.py` asserting `GET /health/live` returns `200` even when DB/Redis are down, and `GET /health/ready` returns `200` when both are up and `503` when either is unreachable. | **Step B (Green)**: Implement `/health/live` and `/health/ready` (with 2s timeouts on `SELECT 1` and Redis `PING`) in `backend/src/main.py` per `contracts/health-and-ssrf.md`; verify `pytest` passes.
- [X] T027 [P] [US4] **Step A (Red)**: Write failing `Vitest` spec in `frontend/src/app/features/access-control/users/user-management.component.spec.ts` verifying server-side page/search params are passed to the API and no nested subscriptions exist. | **Step B (Green)**: Refactor `UserManagementComponent` in `frontend/src/app/features/access-control/users/user-management.component.ts` to server-side pagination using RxJS `switchMap`/`forkJoin`; verify `Vitest` passes.
- [X] T028 [P] [US4] **Step A (Red)**: Write failing `Vitest` spec in `frontend/src/app/features/access-control/roles/role-management.component.spec.ts` verifying server-side pagination params and flattened RxJS `switchMap`/`forkJoin` behavior. | **Step B (Green)**: Refactor `RoleManagementComponent` in `frontend/src/app/features/access-control/roles/role-management.component.ts` to server-side pagination and flattened RxJS; verify `Vitest` passes.
- [X] T029 [P] [US4] **Step A (Red)**: Write failing `Vitest` spec in `frontend/src/app/features/catalog/components/table-virtual-scroll/table-virtual-scroll.component.spec.ts` asserting zero leftover English UI strings (`Loading`, `No columns`, `Rows`, etc.) in rendered DOM. | **Step B (Green)**: Translate all user-facing strings in `frontend/src/app/features/catalog/components/table-virtual-scroll/table-virtual-scroll.component.html` and `.ts` to consistent Persian RTL; verify `Vitest` passes.
- [X] T030 [P] [US4] **Step A (Red)**: Write failing `Vitest` spec in `frontend/src/app/features/auth/login.component.spec.ts` asserting demo credentials and quick-fill buttons are hidden and disabled when `environment.production === true`. | **Step B (Green)**: Gate demo credentials and quick-fill controls behind `!environment.production` in `frontend/src/app/features/auth/login.component.ts` and `.html`; verify `Vitest` passes.

**Checkpoint**: User Story 4 (Admin UI, Localization, Production Readiness) is complete.

---

## Phase 7: Polish & Cross-Cutting Verification

**Purpose**: Final UTF-8 without BOM verification, static security/anti-stub audit, and full regression suite run.

- [X] T031 **Step A (Red)**: Write/run failing verification check in `backend/tests/integration/test_003_quickstart_audit.py` scanning modified `backend/` and `frontend/` files for UTF-8 BOM, `# TODO`, `pass` stubs, `asyncio.create_task`, `create_all`, and hardcoded role-name strings. | **Step B (Green)**: Fix any detected violations, run full `pytest backend/tests/` and `Vitest` (`frontend/`), and verify 100% pass rate.

---

## Dependencies & Execution Order

### Phase Dependencies
- **Phase 1 (Setup)**: No dependencies — start immediately (`T001`, `T002` in parallel).
- **Phase 2 (Foundational)**: Depends on Phase 1 — **BLOCKS** all user stories (`T003` → `T004` → `T005`; `T006`, `T007` in parallel).
- **Phase 3 (US1 - P1)**, **Phase 4 (US2 - P1)**, **Phase 5 (US3 - P2)**, **Phase 6 (US4 - P2)**: All depend on Phase 2 completion.
  - US1 and US2 (both P1) can run in parallel across different files.
  - Within US2: `T017` → `T018`; `T019` → `T020`; `T016`, `T021`, `T022` in parallel.
  - Within US3: `T023` → `T024`; `T025` can run in parallel with `T024` after `T023` (or sequential `015_` → `016_`).
  - Within US4: `T026`–`T030` are all parallelizable (`[P]`).
- **Phase 7 (Polish)**: Depends on Phases 3–6 completion.

### Parallel Example: User Story 1
```bash
# Run all RBAC matrix tasks in parallel (different router files):
T008 (auth.py), T009 (permissions.py, roles.py), T010 (users.py, groups.py),
T011 (audit_logs.py, tags.py), T012 (ingestion.py), T013 (versions/statistics/drift/tables),
T014 (tables.py CatalogRoutine)
```

### Implementation Strategy (MVP First)
1. Complete **Phase 1 + Phase 2** (Foundational linear Alembic chain, SSRF validator, Redis lock).
2. Complete **Phase 3 (US1)** → **STOP & VALIDATE**: Zero-Trust RBAC & SSRF suite green.
3. Complete **Phase 4 (US2)** → **STOP & VALIDATE**: Async Celery exports/AI + keyset trees green.
4. Complete **Phase 5 (US3)** + **Phase 6 (US4)** → **STOP & VALIDATE**: 160k-table p95 < 100ms, bilingual search, Angular & health probes green.
5. Complete **Phase 7 (Polish)** → Final full-suite sign-off.

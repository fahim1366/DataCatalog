# Implementation Plan: Enterprise Hardening, Zero-Trust RBAC, and 800-DB Scale Refactoring (Phase 3)

**Branch**: `003-enterprise-hardening-scale` | **Date**: 2026-12-13 | **Spec**: [spec.md](./spec.md)  
**Input**: Feature specification from `/specs/003-enterprise-hardening-scale/spec.md`

---

## Summary

Phase 3 hardens the Enterprise Data Catalog for zero-trust security and 800-database / 160,000-table / 5,000,000-column scale under Constitution v1.1.0:
1. **Zero-Trust RBAC & SSRF**: Enforce centralized `require_permission` and SQL-pushed `build_table_rbac_filter` across all administrative, permission, ingestion, user/role/group, audit, tag, and table sub-resource endpoints (`versions`, `compare`, `statistics`, `drift`, `change-logs`, `CatalogRoutine`); remove all hardcoded role-name checks; enforce unified `_validate_target_host` SSRF validation (allowing RFC 1918 while blocking loopback, link-local, metadata, unspecified, multicast, and `::ffff:` IPv6-mapped ranges) on connection create/update/test/discover/sync; fail-fast on weak production secrets.
2. **Alembic & PostgreSQL Scale**: Resolve duplicate numeric prefixes in `backend/alembic/versions/` into a clean `001_`–`016_` linear chain, remove all runtime `create_all` and startup `ALTER TABLE` DDL, manage `catalog_table_embeddings` (`vector(1024)` + HNSW) in Alembic `014_`, add `audit_logs_default` partition for 2028+, replace 3 correlated `WITH RECURSIVE` CTEs in `build_table_rbac_filter` with a synchronously maintained `category_closure` table (`015_`) for sub-100ms p95 at 160k tables, fix `effective_description` to `APPROVED_FIRST`, and upgrade `search_vector` + `pg_trgm` for bilingual Persian/English search (`016_`).
3. **Async Celery Jobs, Redis Locks & Keyset Trees**: Convert `GET /reports/export` (XLSX `write_only=True` / streaming CSV with 24h TTL) and `POST /tables/{id}/generate-ai-descriptions` (bounded concurrent batching) to async Celery jobs backed by an `async_jobs` table; replace `_recovering_job_ids` with Redis `SET NX EX` distributed locks; remove `asyncio.create_task` web-worker fallbacks; convert `GET /tables/tree/physical` and `GET /categories/tree` to keyset-paginated lazy loading.
4. **Frontend & DevOps**: Refactor Angular `UserManagementComponent` and `RoleManagementComponent` to server-side pagination and flattened RxJS (`switchMap`/`forkJoin`, zero nested subscribes), translate `table-virtual-scroll` to Persian RTL, gate demo login credentials behind `!environment.production`, and expose Kubernetes `/health/live` and `/health/ready` probes.

---

## Technical Context

- **Language/Version**: Python 3.12+ (Backend), TypeScript 5 / Angular 19+ (Frontend)
- **Primary Dependencies**: FastAPI 0.111+, SQLAlchemy 2.0+ (asyncpg), Alembic 1.13+, Celery 5.4+, Redis 5.0+ (`redis.asyncio` & `redis.Redis`), `openpyxl` 3.1.5+, `pgvector`, RxJS 7+, PrimeNG / Angular Material
- **Storage**: PostgreSQL 16+ (`uuid-ossp`, `pg_trgm`, `btree_gist`, `vector`), Redis 7+ (Broker, Result Backend, Distributed Locks)
- **Testing**: `pytest` + `pytest-asyncio` + `httpx` against real PostgreSQL 16 (`testcontainers` / dedicated PostgreSQL instance in `backend/tests/conftest.py`), Vitest/Jasmine (`frontend/`)
- **Target Platform**: Linux containers (Kubernetes) / Docker Compose; Windows dev environment
- **Project Type**: Full-stack Web Application (`backend/` + `frontend/`)
- **Performance Goals**: Sub-100ms p95 RBAC-filtered table queries at 160k tables; <200ms keyset tree page expansion; <500ms `202 Accepted` dispatch for async exports and AI generation
- **Constraints**: Zero runtime DDL/auto-creation; zero unbounded `SELECT *`; zero `asyncio.create_task` heavy fallbacks; UTF-8 without BOM; 100% Persian RTL UI
- **Scale/Scope**: 800 connected databases, 160,000 tables, 5,000,000+ columns

---

## Constitution Check

*Pre-Design & Post-Design Gate Evaluation against Constitution v1.1.0:*

| Principle | Status | Verification |
|---|---|---|
| **I. Ambiguity Gate** | PASS | All 5 architectural clarifications resolved in `spec.md` (Session 2026-12-13). Zero `NEEDS CLARIFICATION` items remain. |
| **II. Zero-Laziness & Anti-Simplification** | PASS | No `# TODO`, `pass`, or service mocks. Keyset pagination (`limit <= 200`), streaming `yield_per(1000)`, `category_closure` O(1) joins, bulk upserts. |
| **III. Strict Red-Green-Refactor TDD** | PASS | Dedicated Red-Green TDD test plan defined below against real PostgreSQL (`conftest.py`) and Vitest. |
| **IV. Security & Auditing Standards** | PASS | Envelope encryption preserved; `AuditLog` written in same transaction for permission, user/role/group, category, export, and AI description mutations. |
| **V. Zero-Trust RBAC & SSRF Enforcement** | PASS | Complete RBAC route matrix ([contracts/rbac-route-matrix.md](./contracts/rbac-route-matrix.md)); unified `user_rule_matches` with `DENY` precedence; centralized `validate_target_host`; strict prod secret checks. |
| **VI. DB Migration, Async & Localization** | PASS | Linear Alembic chain `001_`–`016_`; zero `create_all()`; `vector(1024)` + HNSW; `audit_logs_default`; Celery + `write_only=True` + Redis `SET NX EX`; Persian RTL + UTF-8. |

---

## Project Structure

### Documentation (this feature)

```text
specs/003-enterprise-hardening-scale/
├── plan.md                              # This file
├── research.md                          # Phase 0 research & architectural decisions
├── data-model.md                        # Alembic renames, 014-016 DDLs, SQLAlchemy models
├── quickstart.md                        # Validation & TDD execution runbook
└── contracts/
    ├── rbac-route-matrix.md             # Centralized RBAC & SSRF route matrix
    ├── async-jobs-api.md                # Celery export/AI job contracts & Redis lock spec
    ├── tree-pagination-api.md           # Keyset-paginated physical & category tree contracts
    └── health-and-ssrf.md               # /health/live, /health/ready & SSRF validator spec
```

### Source Code (affected paths)

```text
backend/
├── alembic/versions/                    # Rename 004-010 -> 004-013; add 014, 015, 016
├── src/
│   ├── main.py                          # Remove startup DDL/create_all; add /health/live, /health/ready
│   ├── core/
│   │   ├── config.py                    # Strengthen prod secret validation; EXPORT_STORAGE_DIR
│   │   ├── database.py                  # Remove ensure_ai_embeddings_schema()
│   │   ├── redis_lock.py                # NEW: SET NX EX + atomic Lua release locks
│   │   └── ssrf.py                      # NEW: centralized validate_target_host()
│   ├── models/
│   │   ├── ai_embeddings.py             # Add typed vector(1024) & HNSW metadata
│   │   ├── async_jobs.py                # NEW: AsyncJob model
│   │   ├── catalog.py                   # APPROVED_FIRST effective_description & bilingual search_vector
│   │   └── rbac.py                      # Add CategoryClosure model
│   ├── api/
│   │   ├── dependencies/rbac.py         # Replace 3x WITH RECURSIVE with category_closure EXISTS
│   │   └── v1/                          # Enforce RBAC matrix, SSRF, keyset trees, 202 async jobs, remove create_task
│   └── services/
│       ├── ai/ollama_service.py         # Bounded concurrent LLM batching (Semaphore(3))
│       ├── catalog/search_service.py    # Bilingual Persian/English normalization & plainto_tsquery
│       ├── rbac/category_service.py     # Transactional category_closure maintenance
│       ├── reporting/report_service.py  # Streaming write_only=True XLSX / CSV export
│       └── workers/tasks.py             # Celery tasks: export, AI desc, TTL cleanup, Redis lock
└── tests/
    ├── security/                        # test_003_rbac_matrix.py, test_003_ssrf_validation.py
    ├── integration/                     # test_003_migrations_and_schema.py, category_closure, async_jobs, trees, health
    └── performance/                     # test_003_rbac_closure_scale.py (160k tables p95 < 100ms)

frontend/
├── angular.json                         # Add fileReplacements for environment.prod.ts
└── src/
    ├── environments/                    # NEW: environment.ts & environment.prod.ts
    └── app/features/
        ├── access-control/users/        # Server-side pagination + switchMap/forkJoin
        ├── access-control/roles/        # Server-side pagination + switchMap/forkJoin
        ├── auth/login.component.ts      # Gate demo credentials behind !environment.production
        └── catalog/components/table-virtual-scroll/  # Persian RTL translation
```

---

## Core Design Specifications

### 1. Exact Alembic Migrations
Full DDL and file rename mapping are in [data-model.md](./data-model.md).
- **Filename Deduplication (`004_`–`013_`)**: Rename the 10 migration files with duplicate prefixes (`004_phase2_sync_and_stats.py` → `007_...`, etc.) while keeping internal `revision` and `down_revision` identifiers intact so existing `alembic_version` tables remain valid.
- **`014_embeddings_audit_default_and_jobs.py`**: Creates `vector` extension, `catalog_table_embeddings` (`embedding_vec vector(1024)` + HNSW index `idx_catalog_table_embeddings_vec_hnsw`), `audit_logs_default` partition + 2028 monthly partitions, and `async_jobs` table.
- **`015_category_closure_table.py`**: Creates `category_closure (ancestor_id, descendant_id, depth)` with covering indexes and backfills all existing categories via a one-time recursive CTE.
- **`016_effective_desc_and_bilingual_search.py`**: Creates `IMMUTABLE normalize_persian_text(TEXT)`, rebuilds `effective_description` (`APPROVED_FIRST`: `approved` → `source` → `ai_suggested`), rebuilds `search_vector` (`simple` normalized + `english`), and adds `pg_trgm` GIN indexes.

### 2. Centralized RBAC Route Matrix
Full endpoint-by-endpoint matrix is in [contracts/rbac-route-matrix.md](./contracts/rbac-route-matrix.md).
- Every endpoint uses `require_permission(PermissionAction.<X>)` or `build_table_rbac_filter(user_ctx, PermissionAction.VIEW_METADATA)`.
- All local permission wrappers (`users.py`, `roles.py`, `audit_logs.py`, `tags.py`, `reports.py`), `groups.py` `is_superadmin`-only checks, and `auth.py` hardcoded role-name string checks (`"STEWARD"`, `"ANALYST"`, `"ADMIN"`) are eliminated.
- `CatalogRoutine` in `/catalog/objects` receives SQL-pushed RBAC filtering across `GLOBAL`, `DATABASE`, and `SCHEMA` rules with `DENY` precedence.

### 3. Redis Distributed Lock Design
Full contract is in [contracts/async-jobs-api.md](./contracts/async-jobs-api.md).
- **Acquire**: `SET lock:sync_recovery:{job_id} <uuid4_token> NX EX 300` (and `lock:ai_desc:{table_id}` with `EX 600`).
- **Release**: Atomic Lua `GET` == `token` → `DEL` in `finally`.
- **Fail-Closed**: No fallback to process-local `_recovering_job_ids` or `asyncio.create_task`; returns `503` when Celery/Redis is unreachable.

### 4. Async Celery Job Contracts
Full HTTP + Celery task contracts are in [contracts/async-jobs-api.md](./contracts/async-jobs-api.md).
- **Catalog Export**: `GET /reports/export` → `202 Accepted` (`AsyncJob` persisted) → Celery `metadata.bulk` streams RBAC-filtered rows (`yield_per(1000)`) via `openpyxl.Workbook(write_only=True)` or streaming CSV → `GET /reports/export/{job_id}/status` & `/download` (owner-restricted, 24h TTL cleanup).
- **AI Descriptions**: `POST /tables/{id}/generate-ai-descriptions` → `202 Accepted` → Celery `metadata.fast` acquires `lock:ai_desc:{table_id}`, runs column batches with `asyncio.Semaphore(3)`, updates progress, writes `AuditLog`.

---

## Red-Green TDD Test Plan (Real PostgreSQL)

Per Constitution III, every test suite uses `backend/tests/conftest.py` (real PostgreSQL 16 via Testcontainers or local PostgreSQL, isolated transactions, zero SQLite/ORM mocks). Each test is written and verified **RED** before implementation, then **GREEN** after implementation.

| Phase / Story | Test File | Red Condition (Before Implementation) | Green Assertion (After Implementation) |
|---|---|---|---|
| **US1: RBAC Matrix** | `tests/security/test_003_rbac_matrix.py` | Unprivileged user succeeds (`200`) on `POST/DELETE /permissions`, `POST /ingestion/bulk`, `GET /users/*`, `GET /tables/{id}/versions`, `compare`, `statistics`, `drift`, `change-logs`, `CatalogRoutine`; group DENY ignored in `audit_logs`/`tags`; hardcoded role names used in `auth.py`. | `403`/`404` for unauthorized users; unified User+Group+Role `DENY`-overrides-`ALLOW` across all matrix endpoints; custom-named role with `VIEW_AUDIT_LOGS` succeeds. |
| **US1: SSRF** | `tests/security/test_003_ssrf_validation.py` | `POST /connections` & `PUT /connections/{id}` accept `127.0.0.1`, `169.254.169.254`, `::1`, `::ffff:127.0.0.1`, `fe80::1`. | All loopback, link-local, metadata, unspecified, multicast, and `::ffff:` mapped hosts return `400`; RFC 1918 (`10.0.0.5`, `192.168.1.10`) is accepted. |
| **US3: Migrations & Schema** | `tests/integration/test_003_migrations_and_schema.py` | Duplicate prefixes exist; `create_all` present; `catalog_table_embeddings` missing from Alembic; `2028-05-01` `audit_logs` insert fails with missing partition error. | Single linear `alembic upgrade head` on empty DB creates `vector(1024)` + HNSW index, `audit_logs_default`, `category_closure`, `async_jobs`; 2028+ `AuditLog` insert succeeds. |
| **US3: Closure, Precedence & Search** | `tests/integration/test_003_category_closure_and_search.py` | `effective_description` returns `source_description` over `approved_description`; `WITH RECURSIVE` used; Persian `ي`/`ك`/ZWNJ search misses `ی`/`ک` rows. | `effective_description` returns `APPROVED_FIRST`; `CategoryService` create/reparent/delete updates `category_closure` atomically; Persian/English queries match normalized `search_vector` & `pg_trgm`. |
| **US3: Scale Benchmark** | `tests/performance/test_003_rbac_closure_scale.py` | `build_table_rbac_filter` with 160k seeded tables + nested categories exceeds 100ms p95. | `build_table_rbac_filter` via `category_closure` achieves p95 < 100ms across 160k tables. |
| **US2: Async Jobs & Redis Lock** | `tests/integration/test_003_async_jobs_and_redis_lock.py` | `GET /reports/export` returns `200` synchronously; `POST /tables/{id}/generate-ai-descriptions` blocks synchronously; `_recovering_job_ids` is in-memory; `asyncio.create_task` fallback runs when Celery offline. | Export & AI return `202` with `job_id`; owner-only status/download works; other user gets `403`; Redis `SET NX EX` prevents concurrent recovery; `503` returned when Celery offline. |
| **US2: Keyset Trees** | `tests/integration/test_003_tree_keyset_pagination.py` | `/tables/tree/physical` & `/categories/tree` return full unpaginated lists. | Single hierarchy level returned with `next_cursor`, `has_more`, `limit <= 200`, deterministic keyset ordering, and RBAC filtering. |
| **US4: Health Probes** | `tests/integration/test_003_health_probes.py` | `/health/live` and `/health/ready` return `404`. | `/health/live` returns `200` even if Redis/DB mocked down; `/health/ready` returns `200` when both up and `503` when either is unreachable. |
| **US4: Frontend** | `frontend/src/app/.../*.spec.ts` | Nested subscribes in User/Role management; English strings in `table-virtual-scroll`; demo creds visible in prod. | Server-side pagination + `switchMap`/`forkJoin` specs pass; Persian RTL strings verified; `!environment.production` hides demo creds. |

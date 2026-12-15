# Quickstart & Red-Green TDD Validation Guide: `003-enterprise-hardening-scale`

**Date**: 2026-12-13  
**Prerequisites**:
- PostgreSQL 16+ with `pgvector` and `pg_trgm` extensions (Docker Testcontainers or local `enterprise_datacatalog` DB)
- Redis 7+ (`REDIS_URL` / `CELERY_BROKER_URL`)
- Python 3.12+ virtualenv (`backend/.venv` or `.venv`)
- Node 20+ / Angular CLI & Vitest (`frontend/`)

---

## 1. Alembic Linear Chain & Clean DB Verification

```powershell
cd D:\DataCatalog\backend
# Verify single head and linear history
alembic heads
alembic history --indicate-current

# Upgrade clean database to head (must succeed without runtime create_all)
alembic upgrade head
```

**Expected**: Exactly one `head` (`016_effective_desc_and_bilingual_search`), zero duplicate numeric prefixes in `backend/alembic/versions/`, `catalog_table_embeddings` with `vector(1024)` + HNSW index, `audit_logs_default` partition, `category_closure` table, `async_jobs` table, `APPROVED_FIRST` `effective_description`, and bilingual `search_vector`.

---

## 2. Red-Green TDD Execution Against Real PostgreSQL

Per Constitution III, every test suite below is written first and verified to **FAIL (Red)** before implementation, then **PASS (Green)** after implementation:

```powershell
cd D:\DataCatalog\backend
pytest tests/security/test_003_rbac_matrix.py -v
pytest tests/security/test_003_ssrf_validation.py -v
pytest tests/integration/test_003_migrations_and_schema.py -v
pytest tests/integration/test_003_category_closure_and_search.py -v
pytest tests/integration/test_003_async_jobs_and_redis_lock.py -v
pytest tests/integration/test_003_tree_keyset_pagination.py -v
pytest tests/integration/test_003_health_probes.py -v
```

### Scale Benchmark Verification (160k Tables)
```powershell
pytest tests/performance/test_003_rbac_closure_scale.py -v
```
**Expected**: `build_table_rbac_filter` with `category_closure` achieves p95 < 100ms across 160,000 seeded tables and nested categories.

---

## 3. Frontend Verification

```powershell
cd D:\DataCatalog\frontend
npm test -- --watch=false
npx ng build --configuration=production
```
**Expected**:
- Zero nested `.subscribe()` in `UserManagementComponent` and `RoleManagementComponent`; server-side pagination tests pass.
- `TableVirtualScrollComponent` renders 100% Persian RTL labels.
- Production build (`environment.prod.ts`) hides and disables demo login credentials in `LoginComponent`.

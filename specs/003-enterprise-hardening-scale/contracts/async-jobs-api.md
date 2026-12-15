# Contract: Async Celery Jobs & Redis Distributed Lock

**Feature**: `003-enterprise-hardening-scale` (FR-012, FR-013, FR-015, SC-005)

---

## 1. Redis Distributed Lock (`backend/src/core/redis_lock.py`)

### Key Schema & Parameters
- **Sync Job Recovery Lock**: `lock:sync_recovery:{job_id}` (TTL: `300` seconds)
- **AI Description Generation Lock**: `lock:ai_desc:{table_id}` (TTL: `600` seconds)
- **Acquire**: `SET <key> <uuid4_token> NX EX <ttl_seconds>`
  - Returns `token` if acquired (`True`), `None` if already held (`False`).
- **Release (Atomic Lua)**:
  ```lua
  if redis.call("get", KEYS[1]) == ARGV[1] then
      return redis.call("del", KEYS[1])
  else
      return 0
  end
  ```
- **Context Manager**: `async with acquire_redis_lock(redis_client, key, ttl_seconds)` (and sync counterpart `acquire_sync_redis_lock` for Celery workers) guarantees release in `finally` only if token matches. If Redis is unavailable, fail closed (raise `503 Service Unavailable`) rather than falling back to process-local memory.
- **No `asyncio.create_task` Fallback**: `connections.py` and `sync_jobs.py` MUST NOT spawn `asyncio.create_task(execute_metadata_sync(...))` when Celery is offline; return `HTTP 503` (`"سرویس پردازش پس‌زمینه (Celery) در دسترس نیست"`).

---

## 2. Async Catalog Export Contract (`GET /api/v1/reports/export`)

### 2.1 Initiate Export
- **Request**: `GET /api/v1/reports/export?format=xlsx|csv|json&connection_id=...&schema_id=...`
- **Auth**: `require_permission(PermissionAction.EXPORT_REPORTS)`
- **Response**: `202 Accepted`
  ```json
  {
    "job_id": "550e8400-e29b-41d4-a716-446655440000",
    "status": "PENDING",
    "format": "xlsx",
    "status_url": "/api/v1/reports/export/550e8400-e29b-41d4-a716-446655440000/status",
    "download_url": "/api/v1/reports/export/550e8400-e29b-41d4-a716-446655440000/download"
  }
  ```
- **Celery Dispatch**: `generate_catalog_export_task.apply_async(args=[str(job_id)], queue="metadata.bulk")`

### 2.2 Poll Export Status
- **Request**: `GET /api/v1/reports/export/{job_id}/status`
- **Auth**: `get_current_user` + ownership check (`async_job.created_by_user_id == user_ctx.user_id` or `user_ctx.is_superadmin`, else `403 Forbidden`).
- **Response**: `200 OK`
  ```json
  {
    "job_id": "550e8400-e29b-41d4-a716-446655440000",
    "status": "RUNNING | COMPLETED | FAILED | EXPIRED",
    "progress_current": 12000,
    "progress_total": 160000,
    "error_message": null,
    "expires_at": "2026-12-14T19:45:00Z"
  }
  ```

### 2.3 Download Export Artifact
- **Request**: `GET /api/v1/reports/export/{job_id}/download`
- **Auth**: `get_current_user` + ownership check (`403 Forbidden` for other users).
- **Behavior**:
  - `409 Conflict` if `status` is `PENDING` or `RUNNING`.
  - `410 Gone` if `status == EXPIRED` or `expires_at < now()` or file missing.
  - `200 OK` using `FileResponse` / `StreamingResponse` (chunk size 64KB) with `Content-Disposition: attachment; filename="catalog_export_{job_id}.{ext}"`.
- **Worker Implementation**:
  - Uses `build_table_rbac_filter(user_ctx, PermissionAction.VIEW_METADATA)` inside the worker for the requesting `created_by_user_id`.
  - Streams rows via `await db.stream(stmt)` (`execution_options={"yield_per": 1000}`).
  - XLSX uses `openpyxl.Workbook(write_only=True)` (zero full-workbook cell styling loops in memory); CSV uses incremental `csv.writer` with UTF-8 BOM.
  - Sets `expires_at = now() + timedelta(hours=24)`.
  - Celery Beat task `cleanup_expired_exports_task` runs hourly to delete expired files from `EXPORT_STORAGE_DIR` and mark `AsyncJob.status = EXPIRED`.

---

## 3. Async AI Description Generation Contract

### 3.1 Trigger AI Generation
- **Request**: `POST /api/v1/tables/{table_id}/generate-ai-descriptions`
- **Auth**: `get_current_user` + `CategoryService.resolve_effective_permission(..., EntityType.TABLE, table_id, PermissionAction.EDIT_DESCRIPTION) == ALLOW`
- **Response**: `202 Accepted`
  ```json
  {
    "job_id": "770e8400-e29b-41d4-a716-446655440111",
    "table_id": "110e8400-e29b-41d4-a716-446655440222",
    "status": "PENDING",
    "status_url": "/api/v1/ai/jobs/770e8400-e29b-41d4-a716-446655440111/status"
  }
  ```
- **Celery Dispatch**: `generate_ai_descriptions_task.apply_async(args=[str(job_id)], queue="metadata.fast")`

### 3.2 Poll AI Job Status
- **Request**: `GET /api/v1/ai/jobs/{job_id}/status`
- **Auth**: `get_current_user` + ownership check (`created_by_user_id == user_ctx.user_id` or `is_superadmin`).
- **Response**: `200 OK`
  ```json
  {
    "job_id": "770e8400-e29b-41d4-a716-446655440111",
    "status": "RUNNING | COMPLETED | FAILED",
    "progress_current": 15,
    "progress_total": 40,
    "error_message": null
  }
  ```
- **Worker Implementation**:
  - Acquires Redis lock `lock:ai_desc:{table_id}` (TTL `600s`).
  - Chunks columns into batches of 5 and executes LLM calls concurrently with `asyncio.Semaphore(3)` (bounded concurrency).
  - Updates `progress_current`, persists `ai_suggested_description` and `ai_suggested_descriptions`, and writes `GENERATE_AI_DESCRIPTIONS` `AuditLog` in the same DB transaction.

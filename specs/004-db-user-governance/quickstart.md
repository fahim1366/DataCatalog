# Quickstart & Validation Guide: Database User Governance & Monitoring

**Feature**: `004-db-user-governance`

## Prerequisites
- PostgreSQL test/dev instance running and configured via `DATABASE_URL` / `TEST_DATABASE_URL`.
- Python virtual environment with backend dependencies (`pytest`, `alembic`, `httpx`, `sqlalchemy`).
- Node.js & npm in `frontend/` for Angular unit tests (`vitest`).

## Validation Sequence (Red-Green TDD)

1. **Apply Database Migration**:
   ```powershell
   alembic upgrade head
   ```
   Verify `017_db_user_governance` applies cleanly (adds `assigned_expert_id`, `assigned_expert_name`, `assigned_at` to `database_connections` and creates `db_user_annotations`).

2. **Backend Integration Tests (Real PostgreSQL)**:
   Run the dedicated test suite (written Red-first before implementation, then Green after):
   ```powershell
   pytest backend/tests/integration/test_db_user_governance.py -v
   ```
   Verifies:
   - `403 Forbidden` when caller lacks `MANAGE_DB_USERS` on `GET /db-users`, `PATCH /assignment`, and `PATCH /db-users/{username}/description`.
   - `PATCH /assignment` persists `assigned_expert_id`, `assigned_expert_name`, and `assigned_at`, supports unassignment, and writes `UPDATE_DB_EXPERT_ASSIGNMENT` to `audit_logs` with `old`/`new` diff.
   - `PATCH /db-users/{username}/description` upserts `db_user_annotations` and writes `UPDATE_DB_USER_DESCRIPTION` to `audit_logs` with `old`/`new` diff.
   - `GET /db-users` returns `server_host`, `server_port`, `engine_type`, `database_name`, assignment fields, and merges saved `description` into live extracted users.

3. **Frontend Component Tests (Vitest)**:
   ```powershell
   cd frontend; npx ng test --watch=false
   ```
   Verifies banner metadata rendering (`host:port`, `engine_type`), inline expert & Jalali date assignment save flow, inline table `توضیحات` editing/saving, and Persian success/error alerts.

4. **Migration Rollback Check**:
   ```powershell
   alembic downgrade -1
   alembic upgrade head
   ```

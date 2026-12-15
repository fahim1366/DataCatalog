# Implementation Plan: Database User Governance & Monitoring Enhancements

**Branch**: `004-db-user-governance` | **Date**: 2026-12-13 | **Spec**: [spec.md](file:///d:/DataCatalog/specs/004-db-user-governance/spec.md)

**Input**: Feature specification from `/specs/004-db-user-governance/spec.md`

## Summary

Enhance the Database User Monitoring feature (`/admin/db-users`) with persistent governance metadata, expert assignment tracking, per-database-user governance notes, and immutable audit logging:
1. **Database Schema (`017_db_user_governance.py`)**: Add `assigned_expert_id` (FK -> `users.id ON DELETE SET NULL`), `assigned_expert_name` (`VARCHAR(255)`), and `assigned_at` (`TIMESTAMPTZ`) to `database_connections`, and create `db_user_annotations` with `UNIQUE (connection_id, db_username)`.
2. **Backend API (`backend/src/api/v1/db_users.py` & `connections.py`)**: Enrich `GET /api/v1/connections/{connection_id}/db-users` with server metadata (`server_host`, `server_port`, `engine_type`, `database_name`), expert assignment fields, and merged `description` values from `db_user_annotations`. Add `PATCH /api/v1/connections/{connection_id}/assignment` and `PATCH /api/v1/connections/{connection_id}/db-users/{db_username}/description`, both protected by `require_permission(PermissionAction.MANAGE_DB_USERS)` and emitting immutable `AuditLog` entries (`UPDATE_DB_EXPERT_ASSIGNMENT`, `UPDATE_DB_USER_DESCRIPTION`) with before/after diffs in the same transaction.
3. **Frontend UI (`frontend/src/app/features/access-control/db-users/`)**: Update the Database Banner to show `نام سرور پایگاه داده` (`host:port`), `نوع پایگاه داده` (`engine_type`), and an inline editable expert selector/input + Jalali date picker with Save; update the Users Table with a dedicated `توضیحات` column with inline edit/save and Persian success/error alerts.
4. **Strict Red-Green TDD**: Write failing `pytest` integration tests against real PostgreSQL (and Vitest component tests) first, verify Red, implement, and verify Green.

## Technical Context

**Language/Version**: Python 3.11+ (backend), TypeScript ~6.0 / Angular 22.1 (frontend)
**Primary Dependencies**: FastAPI, SQLAlchemy 2.0 (async `AsyncSession`), Alembic, Pydantic v2, Angular Standalone Components + Signals + PrimeNG 20.4 + RxJS 7.8
**Storage**: PostgreSQL 16+ (via `asyncpg` & Alembic linear migration chain)
**Testing**: `pytest` + `httpx.AsyncClient` against real PostgreSQL (backend); `vitest` via `ng test` (frontend)
**Target Platform**: Linux/Windows server (FastAPI/Uvicorn) + modern evergreen browsers (Persian RTL)
**Project Type**: Full-stack web application (`backend/` + `frontend/`)
**Performance Goals**: Single-query annotation fetch (`WHERE connection_id = :id`) alongside live DB user extraction; zero N+1 queries
**Constraints**: Alembic-only schema management (no `create_all`), UTF-8 without BOM, Persian RTL UI/error messages, zero-trust RBAC (`MANAGE_DB_USERS`), SSRF validation preserved, no new external npm/pip dependencies required
**Scale/Scope**: Designed for 800 database connections and their active database user/role rosters

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

- **I. Ambiguity Gate**: PASSED — 4 critical ambiguities resolved via `/speckit-clarify` (hybrid expert selection, unassignment/default date behavior, before/after audit diffs, `MANAGE_DB_USERS` on GET & PATCH).
- **II. Zero-Laziness & Anti-Simplification**: PASSED — Real PostgreSQL queries, `INSERT ... ON CONFLICT DO UPDATE` upsert for `db_user_annotations`, single-query batch load of annotations for a connection (no N+1), no `# TODO` or stubbed service returns.
- **III. Strict Red-Green-Refactor TDD**: PASSED — Integration tests (`backend/tests/integration/test_db_user_governance.py`) and frontend specs (`db-user-monitor.component.spec.ts`) will be written and run to fail (Red) before implementation.
- **IV. Security & Auditing Standards**: PASSED — Credentials remain envelope-encrypted; both mutations emit immutable `AuditLog` records in the same transaction; SSRF validation (`validate_target_host`) retained on `GET /db-users`.
- **V. Zero-Trust RBAC & SSRF Enforcement**: PASSED — `require_permission(PermissionAction.MANAGE_DB_USERS)` enforced on `GET /db-users`, `PATCH /assignment`, and `PATCH /db-users/{db_username}/description`.
- **VI. Database Migration, Async Execution & Localization Discipline**: PASSED — Single linear Alembic migration `017_db_user_governance` chaining from `016_desc_and_bilingual_search`; UTF-8 source files; Persian RTL labels and error/success alerts.

*Post-Phase 1 Re-Check*: All design artifacts (`data-model.md`, `contracts/db-user-governance-api.md`, `research.md`) satisfy all six principles with zero exceptions needed.

## Project Structure

### Documentation (this feature)

```text
specs/004-db-user-governance/
├── plan.md              # This file (/speckit-plan command output)
├── research.md          # Phase 0 output (/speckit-plan command)
├── data-model.md        # Phase 1 output (/speckit-plan command)
├── quickstart.md        # Phase 1 output (/speckit-plan command)
├── contracts/
│   └── db-user-governance-api.md
└── tasks.md             # Phase 2 output (/speckit-tasks command - NOT created by /speckit-plan)
```

### Source Code (repository root)

```text
backend/
├── alembic/versions/
│   └── 017_db_user_governance.py          # New migration (revises 016_desc_and_bilingual_search)
├── src/
│   ├── models/
│   │   ├── connections.py                 # Extend DatabaseConnection + add DbUserAnnotation
│   │   └── __init__.py                    # Export DbUserAnnotation if applicable
│   ├── schemas/
│   │   └── db_users.py                    # Pydantic request/response schemas (or in api/v1/db_users.py)
│   └── api/v1/
│       ├── db_users.py                    # Enrich GET /db-users + PATCH description
│       └── connections.py                 # Add PATCH /connections/{id}/assignment (or in db_users.py)
└── tests/integration/
    └── test_db_user_governance.py         # Real PostgreSQL RBAC, persistence, merge & audit tests

frontend/
└── src/app/
    ├── shared/utils/
    │   └── jalali-date.util.ts            # Pure TS Jalali<->Gregorian converter & formatter
    └── features/access-control/
        ├── models/db-user.models.ts       # Updated interfaces for DbUserMonitorResponse & mutations
        ├── services/db-user.service.ts    # Updated GET + PATCH assignment & description methods
        └── db-users/
            ├── db-user-monitor.component.ts
            ├── db-user-monitor.component.html
            ├── db-user-monitor.component.css
            └── db-user-monitor.component.spec.ts
```

**Structure Decision**: Existing `backend/` + `frontend/` monorepo structure is preserved, extending the existing `db-users` and `connections` modules cleanly.

## Complexity Tracking

No constitution violations or architectural exceptions required.

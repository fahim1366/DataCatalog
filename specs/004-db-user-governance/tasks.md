# Tasks: Database User Governance & Monitoring Enhancements

**Input**: Design documents from `/specs/004-db-user-governance/`
**Prerequisites**: [plan.md](file:///d:/DataCatalog/specs/004-db-user-governance/plan.md), [spec.md](file:///d:/DataCatalog/specs/004-db-user-governance/spec.md), [research.md](file:///d:/DataCatalog/specs/004-db-user-governance/research.md), [data-model.md](file:///d:/DataCatalog/specs/004-db-user-governance/data-model.md), [db-user-governance-api.md](file:///d:/DataCatalog/specs/004-db-user-governance/contracts/db-user-governance-api.md), [quickstart.md](file:///d:/DataCatalog/specs/004-db-user-governance/quickstart.md)

**Tests**: Strict Red-Green TDD is REQUIRED per feature specification and Constitution Principle III. Failing tests MUST be written and verified Red before implementing each story's production code.

**Organization**: Tasks are grouped by user story (`US1`, `US2`, `US3`) to enable independent implementation and testing of each story.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies on incomplete tasks)
- **[Story]**: Which user story this task belongs to (`US1`, `US2`, `US3`)
- Exact file paths are included in every task description.

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Verify baseline migration state and prepare shared frontend date utility and test scaffolding.

- [X] T001 Verify Alembic current head is `016_desc_and_bilingual_search` and PostgreSQL test environment is reachable via `alembic current` in `backend/alembic/`
- [X] T002 [P] Create pure TypeScript Jalali-to-Gregorian and Gregorian-to-Jalali conversion/formatting utility in `frontend/src/app/shared/utils/jalali-date.util.ts`
- [X] T003 [P] Create unit tests for Jalali date conversion/formatting (Persian/ASCII digits, ISO UTC round-trip) in `frontend/src/app/shared/utils/jalali-date.util.spec.ts`

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Database schema migration and SQLAlchemy ORM models required by all three user stories.

**⚠️ CRITICAL**: No user story implementation can begin until this phase is complete.

- [X] T004 Create Alembic migration `backend/alembic/versions/017_db_user_governance.py` (`revision = "017_db_user_governance"`, `down_revision = "016_desc_and_bilingual_search"`): add `assigned_expert_id` (`UUID`, nullable, FK -> `users.id` `ON DELETE SET NULL`, indexed), `assigned_expert_name` (`VARCHAR(255)`, nullable), and `assigned_at` (`TIMESTAMPTZ`, nullable) to `database_connections`; create `db_user_annotations` (`id` `UUID` PK, `connection_id` `UUID` NOT NULL FK -> `database_connections.id` `ON DELETE CASCADE` indexed, `db_username` `VARCHAR(255)` NOT NULL, `description` `TEXT` nullable, `updated_by_id` `UUID` nullable FK -> `users.id` `ON DELETE SET NULL`, `updated_at` `TIMESTAMPTZ` NOT NULL `server_default=clock_timestamp()`, `UNIQUE (connection_id, db_username)`) with full `downgrade()` support
- [X] T005 Run `alembic upgrade head` (and verify `alembic downgrade -1` then `alembic upgrade head`) against PostgreSQL in `backend/alembic/`
- [X] T006 Update `DatabaseConnection` model with `assigned_expert_id`, `assigned_expert_name`, `assigned_at`, `assigned_expert` relationship, and `user_annotations` relationship, and add `DbUserAnnotation` model with `uq_db_user_annotations_conn_user` constraint in `backend/src/models/connections.py` (and export in `backend/src/models/__init__.py` if needed)
- [X] T007 [P] Update TypeScript interfaces (`DatabaseUserItem` with `description: string | null`, `DbUserMonitorResponse`, `UpdateConnectionAssignmentRequest`, `ConnectionAssignmentResponse`, `UpdateDbUserDescriptionRequest`, `DbUserDescriptionResponse`) in `frontend/src/app/features/access-control/models/db-user.models.ts`

**Checkpoint**: Database schema, ORM models, and shared frontend models are ready. User story Red-Green TDD cycles can now begin.

---

## Phase 3: User Story 1 - View Database Server Governance Context & Live User Privileges (Priority: P1) 🎯 MVP

**Goal**: Enrich `GET /api/v1/connections/{connection_id}/db-users` with server identity (`server_host`, `server_port`, `engine_type`, `database_name`), expert assignment metadata (`assigned_expert_id`, `assigned_expert_name`, `assigned_at`), and merged per-user `description` from `db_user_annotations`, and display them in the Database Banner and Users Table.

**Independent Test**: Request `GET /api/v1/connections/{connection_id}/db-users` as an authorized user (with `MANAGE_DB_USERS`) for a connection having an assigned expert and saved `db_user_annotations`, and verify the structured response and rendered Angular banner (`نام سرور پایگاه داده`, `نوع پایگاه داده`, assigned expert + Jalali date) and `توضیحات` column.

### Tests for User Story 1 (Red-First TDD) ⚠️

> **NOTE: Write these tests FIRST and verify they FAIL (Red) before implementing US1 production code.**

- [X] T008 [P] [US1] Write failing pytest integration tests for `GET /api/v1/connections/{connection_id}/db-users` verifying `403 Forbidden` without `MANAGE_DB_USERS`, `404` on missing connection, structured server/assignment metadata fields, and merging of `db_user_annotations.description` into live extracted users in `backend/tests/integration/test_db_user_governance.py`
- [X] T009 [P] [US1] Write failing Vitest component tests verifying Database Banner renders `نام سرور پایگاه داده` (`host:port`), `نوع پایگاه داده` (`engine_type`), assigned expert/Jalali date, and Users Table renders `توضیحات` column from `DbUserMonitorResponse` in `frontend/src/app/features/access-control/db-users/db-user-monitor.component.spec.ts`

### Implementation for User Story 1

- [X] T010 [US1] Update `DatabaseUserResponse` (add `description: Optional[str] = None`), add `DbUserMonitorResponse`, batch-query `DbUserAnnotation` for `connection_id`, and return enriched `DbUserMonitorResponse` in `GET /api/v1/connections/{connection_id}/db-users` in `backend/src/api/v1/db_users.py`
- [X] T011 [US1] Update `DbUserService.getDatabaseUsers(connectionId)` to return `Observable<DbUserMonitorResponse>` in `frontend/src/app/features/access-control/services/db-user.service.ts`
- [X] T012 [US1] Update `DbUserMonitorComponent` signals (`monitorMetadata`, `users`) to consume `DbUserMonitorResponse` in `frontend/src/app/features/access-control/db-users/db-user-monitor.component.ts`
- [X] T013 [US1] Update Database Banner (`نام سرور پایگاه داده` `host:port`, `نوع پایگاه داده` `engine_type`, expert & Jalali date display) and Users Table (`توضیحات` column) in `frontend/src/app/features/access-control/db-users/db-user-monitor.component.html` and `frontend/src/app/features/access-control/db-users/db-user-monitor.component.css`
- [X] T014 [US1] Run US1 tests (`pytest backend/tests/integration/test_db_user_governance.py -k "get_db_users" -v` and `npx ng test --watch=false`) and verify Green

**Checkpoint**: User Story 1 is fully functional and testable independently (MVP).

---

## Phase 4: User Story 2 - Assign or Update Responsible Expert & Assignment Date (Priority: P2)

**Goal**: Provide `PATCH /api/v1/connections/{connection_id}/assignment` protected by `MANAGE_DB_USERS` supporting hybrid catalog-user selection or custom expert name, unassignment, default `assigned_at`, and immutable `UPDATE_DB_EXPERT_ASSIGNMENT` `AuditLog` with `old`/`new` diff, wired to an inline editable control + Jalali date picker in the Database Banner.

**Independent Test**: Call `PATCH /api/v1/connections/{connection_id}/assignment` (or save via the banner UI), verify persistence in `database_connections`, verify `UPDATE_DB_EXPERT_ASSIGNMENT` row in `audit_logs` with `old`/`new` diff, and verify `403` for unauthorized callers.

### Tests for User Story 2 (Red-First TDD) ⚠️

> **NOTE: Write these tests FIRST and verify they FAIL (Red) before implementing US2 production code.**

- [X] T015 [P] [US2] Write failing pytest integration tests for `PATCH /api/v1/connections/{connection_id}/assignment` verifying `403` without `MANAGE_DB_USERS`, catalog-user assignment (`assigned_expert_id` + auto-populated `assigned_expert_name`), custom free-text expert assignment (`assigned_expert_id = None`), default `assigned_at` when omitted, unassignment clearing all 3 fields, and immutable `UPDATE_DB_EXPERT_ASSIGNMENT` `AuditLog` entry with `old`/`new` diff in `backend/tests/integration/test_db_user_governance.py`
- [X] T016 [P] [US2] Write failing Vitest tests for inline expert selector/input, Jalali date picker input, Save button calling `PATCH /connections/{id}/assignment`, and Persian success/error alerts in `frontend/src/app/features/access-control/db-users/db-user-monitor.component.spec.ts`

### Implementation for User Story 2

- [X] T017 [US2] Add `UpdateConnectionAssignmentRequest` and `ConnectionAssignmentResponse` schemas and implement `PATCH /api/v1/connections/{connection_id}/assignment` (`require_permission(PermissionAction.MANAGE_DB_USERS)`, user lookup if `assigned_expert_id` set, hybrid/unassign logic, default UTC `assigned_at`, and `AuditLog` `UPDATE_DB_EXPERT_ASSIGNMENT` with `old`/`new` `diff_jsonb` in same transaction) in `backend/src/api/v1/connections.py`
- [X] T018 [US2] Add `updateConnectionAssignment(connectionId, payload)` to `DbUserService` in `frontend/src/app/features/access-control/services/db-user.service.ts`
- [X] T019 [US2] Load catalog users list for expert selector, add inline edit/save state signals, Jalali date parsing/formatting, and Persian success/error alerts in `frontend/src/app/features/access-control/db-users/db-user-monitor.component.ts`
- [X] T020 [US2] Add inline editable expert selector/input + Jalali date input + Save/Cancel/Clear controls under `تخصیص کارشناس مسئول و تاریخ تخصیص:` in `frontend/src/app/features/access-control/db-users/db-user-monitor.component.html` and `frontend/src/app/features/access-control/db-users/db-user-monitor.component.css`
- [X] T021 [US2] Run US2 tests (`pytest backend/tests/integration/test_db_user_governance.py -k "assignment" -v` and `npx ng test --watch=false`) and verify Green

**Checkpoint**: User Stories 1 AND 2 both work independently.

---

## Phase 5: User Story 3 - Maintain Per-Database-User Governance Notes (Priority: P3)

**Goal**: Provide `PATCH /api/v1/connections/{connection_id}/db-users/{db_username}/description` protected by `MANAGE_DB_USERS` using PostgreSQL `INSERT ... ON CONFLICT DO UPDATE` upsert on `db_user_annotations`, emitting immutable `UPDATE_DB_USER_DESCRIPTION` `AuditLog` with `old`/`new` diff in the same transaction, wired to inline edit & save in the Users Table `توضیحات` column.

**Independent Test**: Call `PATCH /api/v1/connections/{connection_id}/db-users/{db_username}/description` (or edit inline in the table), verify upsert in `db_user_annotations`, verify `GET /db-users` returns the updated `description`, verify `UPDATE_DB_USER_DESCRIPTION` `AuditLog` contains `old` and `new` descriptions, and verify `403` for unauthorized callers.

### Tests for User Story 3 (Red-First TDD) ⚠️

> **NOTE: Write these tests FIRST and verify they FAIL (Red) before implementing US3 production code.**

- [X] T022 [P] [US3] Write failing pytest integration tests for `PATCH /api/v1/connections/{connection_id}/db-users/{db_username}/description` verifying `403` without `MANAGE_DB_USERS`, insert & subsequent update upsert on `(connection_id, db_username)`, clearing description to `null`/empty, merge into `GET /db-users`, and immutable `UPDATE_DB_USER_DESCRIPTION` `AuditLog` entry with `old`/`new` diff in `backend/tests/integration/test_db_user_governance.py`
- [X] T023 [P] [US3] Write failing Vitest tests for inline `توضیحات` cell editing, Save calling `PATCH /connections/{id}/db-users/{username}/description`, updating table state, and Persian success/error alerts in `frontend/src/app/features/access-control/db-users/db-user-monitor.component.spec.ts`

### Implementation for User Story 3

- [X] T024 [US3] Add `UpdateDbUserDescriptionRequest` and `DbUserDescriptionResponse` schemas and implement `PATCH /api/v1/connections/{connection_id}/db-users/{db_username}/description` (`require_permission(PermissionAction.MANAGE_DB_USERS)`, read existing annotation for `old` diff, PostgreSQL `INSERT ... ON CONFLICT (connection_id, db_username) DO UPDATE`, and `AuditLog` `UPDATE_DB_USER_DESCRIPTION` in same transaction) in `backend/src/api/v1/db_users.py`
- [X] T025 [US3] Add `updateDbUserDescription(connectionId, dbUsername, description)` to `DbUserService` in `frontend/src/app/features/access-control/services/db-user.service.ts`
- [X] T026 [US3] Add per-row inline description edit state (`editingUsername`, `editingDescriptionText`, `savingDescriptionUsername`) and save/cancel handlers with Persian success/error alerts in `frontend/src/app/features/access-control/db-users/db-user-monitor.component.ts`
- [X] T027 [US3] Add inline edit input, Save/Cancel buttons, and Persian alert banner for `توضیحات` column in `frontend/src/app/features/access-control/db-users/db-user-monitor.component.html` and `frontend/src/app/features/access-control/db-users/db-user-monitor.component.css`
- [X] T028 [US3] Run US3 tests (`pytest backend/tests/integration/test_db_user_governance.py -k "description" -v` and `npx ng test --watch=false`) and verify Green

**Checkpoint**: All three user stories are independently functional and verified.

---

## Phase 6: Polish & Cross-Cutting Concerns

**Purpose**: Full end-to-end validation, regression checks, UTF-8 / RTL / code quality review.

- [X] T029 Run full backend governance & access-control test suite (`pytest backend/tests/integration/test_db_user_governance.py -v`) and verify all tests pass
- [X] T030 [P] Run full frontend test suite and production build check (`cd frontend; npx ng test --watch=false; npx ng build --configuration development`)
- [X] T031 Verify all modified/created files are UTF-8 (no BOM), contain consistent Persian RTL strings, and have no `# TODO` or placeholder code per [quickstart.md](file:///d:/DataCatalog/specs/004-db-user-governance/quickstart.md)

---

## Dependencies & Execution Order

### Phase Dependencies
- **Phase 1 (Setup)**: No dependencies — can start immediately (`T002`, `T003` parallel with `T001`).
- **Phase 2 (Foundational)**: Depends on `T001` (`T004` → `T005` → `T006`, with `T007` in parallel). **BLOCKS all user stories.**
- **Phase 3 (US1 - P1)**: Depends on Phase 2 (`T008`, `T009` parallel Red tests → `T010`, `T011` → `T012`, `T013` → `T014`).
- **Phase 4 (US2 - P2)**: Depends on Phase 2 (`T015`, `T016` parallel Red tests → `T017`, `T018` → `T019`, `T020` → `T021`). Integrates cleanly into the banner built in US1.
- **Phase 5 (US3 - P3)**: Depends on Phase 2 (`T022`, `T023` parallel Red tests → `T024`, `T025` → `T026`, `T027` → `T028`). Integrates cleanly into the table built in US1.
- **Phase 6 (Polish)**: Depends on Phases 3, 4, and 5 completion.

### Parallel Opportunities
- `T002`, `T003` (Jalali utility + tests) can run in parallel with `T001` and `T004`–`T006`.
- `T007` (frontend models) can run in parallel with `T004`–`T006` (backend migration & ORM).
- Within each User Story, backend integration tests (`T008`, `T015`, `T022`) and frontend Vitest specs (`T009`, `T016`, `T023`) can be written in parallel.
- Backend endpoint implementation (`T010`, `T017`, `T024`) and frontend service updates (`T011`, `T018`, `T025`) can proceed in parallel once tests are Red.

---

## Implementation Strategy

### MVP First (User Story 1 Only)
1. Complete Phase 1 (Setup) + Phase 2 (Foundational: migration `017_db_user_governance.py` + models).
2. Complete Phase 3 (US1: Red tests → enriched `GET /db-users` → banner & `توضیحات` column display → Green).
3. Validate US1 independently before moving to US2 and US3.

### Incremental Delivery
- **Increment 1 (US1)**: Visibility of server identity, expert assignment, and per-user notes.
- **Increment 2 (US2)**: Inline expert & Jalali date assignment with `UPDATE_DB_EXPERT_ASSIGNMENT` audit logging.
- **Increment 3 (US3)**: Inline per-user `توضیحات` editing with `UPDATE_DB_USER_DESCRIPTION` old/new diff audit logging.

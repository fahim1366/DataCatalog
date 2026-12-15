# Research & Design Decisions: Database User Governance & Monitoring Enhancements

**Feature**: `004-db-user-governance` | **Date**: 2026-12-13

## 1. Structured Response Shape for `GET /api/v1/connections/{connection_id}/db-users`

- **Decision**: Return a structured object (`DbUserMonitorResponse`) containing `server_host`, `server_port`, `engine_type`, `database_name`, `assigned_expert_id`, `assigned_expert_name`, `assigned_at`, and `users: List[DatabaseUserResponse]` (where each user item includes `description: Optional[str] = None` alongside `oid`, `username`, `can_login`, `is_superuser`, `can_create_db`, `can_create_role`, `connection_limit`, `valid_until`, `member_of_roles`, `active_sessions`).
- **Rationale**: Returning server governance metadata and the enriched user list in a single atomic response avoids a second round-trip, guarantees the UI banner and table are synchronized with the same connection snapshot, and directly satisfies the requirement to enrich `GET /db-users` with server info, expert assignment, and per-user annotations.
- **Alternatives considered**: Keeping `List[DatabaseUserResponse]` as a bare array and relying on `GET /connections/{id}` separately — rejected because it splits governance state across two requests and makes `GET /db-users` incomplete on its own.

## 2. Hybrid Expert Assignment (`assigned_expert_id` + `assigned_expert_name`)

- **Decision**: Support both catalog-user selection and custom free-text expert names in `PATCH /api/v1/connections/{connection_id}/assignment`:
  - If `assigned_expert_id` is provided: verify the user exists in `users` (returning 404 if not found) and default `assigned_expert_name` from the user's `full_name` or `username` if `assigned_expert_name` is omitted; allow explicit override if provided.
  - If `assigned_expert_id` is `null` and `assigned_expert_name` is non-empty: store `assigned_expert_id = None` and the trimmed `assigned_expert_name`.
  - If both `assigned_expert_id` and `assigned_expert_name` are `null`/empty: treat as unassignment and clear `assigned_expert_id`, `assigned_expert_name`, and `assigned_at` to `None`.
  - If assigning an expert (either ID or name is non-empty) and `assigned_at` is omitted/`null`: default `assigned_at` to `datetime.now(timezone.utc)`.
- **Rationale**: Matches Clarifications Q1 & Q2, handles deleted catalog users gracefully (`ON DELETE SET NULL` preserves `assigned_expert_name` and `assigned_at`), and avoids orphaned dates.
- **Alternatives considered**: Strictly requiring `assigned_expert_id` FK — rejected because external/legacy DBAs may not have catalog accounts.

## 3. Upsert & Concurrency for `db_user_annotations`

- **Decision**: Use PostgreSQL `INSERT ... ON CONFLICT (connection_id, db_username) DO UPDATE` via SQLAlchemy `postgresql.insert` (after reading any existing description for the `AuditLog` `old` value within the same transaction).
- **Rationale**: Complies with Constitution Principle II (no race-prone check-then-insert ORM patterns) and guarantees uniqueness on `(connection_id, db_username)` under concurrent edits.
- **Alternatives considered**: ORM `SELECT` followed by conditional `add()`/`flush()` — rejected due to `UniqueViolation` race conditions under concurrent requests.

## 4. Immutable Audit Logging (`AuditLog`)

- **Decision**: Emit `AuditLog` records in the same `AsyncSession` transaction as the mutation, using `EntityType.DATABASE` and `entity_id = conn.id`:
  - `UPDATE_DB_EXPERT_ASSIGNMENT`: `diff_jsonb = {"old": {"assigned_expert_id": ..., "assigned_expert_name": ..., "assigned_at": ...}, "new": {"assigned_expert_id": ..., "assigned_expert_name": ..., "assigned_at": ...}}`
  - `UPDATE_DB_USER_DESCRIPTION`: `diff_jsonb = {"db_username": db_username, "old": {"description": old_desc}, "new": {"description": new_desc}}`
- **Rationale**: Complies with Constitution Principle IV and Clarifications Q3; `EntityType.DATABASE` is already present in `entity_type_enum` so no PostgreSQL enum alteration is needed.
- **Alternatives considered**: Adding a new `EntityType` enum value — unnecessary since both mutations govern a `DatabaseConnection` (`DATABASE`).

## 5. Jalali Date Handling in Angular Frontend (Zero New Dependencies)

- **Decision**: Implement a lightweight, zero-dependency TypeScript Jalali-Gregorian conversion utility (`jalali-date.util.ts`) using standard astronomical/tabular Jalali arithmetic and `Intl.DateTimeFormat('fa-IR-u-ca-persian')` for display, paired with an inline Jalali date input (`YYYY/MM/DD` Persian/ASCII digits supported) and quick "امروز" (Today) button in `DbUserMonitorComponent`.
- **Rationale**: `frontend/package.json` has no third-party Jalali datepicker package; a pure TypeScript utility avoids adding external npm dependencies, supports RTL Persian dates cleanly, and converts deterministically to/from ISO-8601 UTC timestamps for the backend API.
- **Alternatives considered**: Installing a third-party Angular Jalali datepicker package — unnecessary dependency overhead for a single inline date field.

# API Contracts: Database User Governance & Monitoring

**Feature**: `004-db-user-governance` | **Base Prefix**: `/api/v1`

---

## 1. `GET /api/v1/connections/{connection_id}/db-users`

- **Auth & RBAC**: Requires `require_permission(PermissionAction.MANAGE_DB_USERS)`.
- **Path Params**: `connection_id: UUID`
- **Response `200 OK`** (`DbUserMonitorResponse`):
```json
{
  "connection_id": "uuid",
  "server_host": "10.0.1.25",
  "server_port": 5432,
  "engine_type": "POSTGRESQL",
  "database_name": "analytics_db",
  "assigned_expert_id": "uuid | null",
  "assigned_expert_name": "علی رضایی | null",
  "assigned_at": "2026-12-13T10:00:00Z | null",
  "users": [
    {
      "oid": "16384",
      "username": "etl_reader",
      "can_login": true,
      "is_superuser": false,
      "can_create_db": false,
      "can_create_role": false,
      "connection_limit": -1,
      "valid_until": null,
      "member_of_roles": ["readonly_role"],
      "active_sessions": 2,
      "description": "حساب سرویس ETL شبانه | null"
    }
  ]
}
```
- **Errors**:
  - `401 Unauthorized` / `403 Forbidden`: Missing/insufficient `MANAGE_DB_USERS` permission.
  - `404 Not Found`: Connection does not exist (Persian detail).
  - `400 Bad Request` / `504 Gateway Timeout`: SSRF validation, unsupported engine, or target DB connection error (Persian detail).

---

## 2. `PATCH /api/v1/connections/{connection_id}/assignment`

- **Auth & RBAC**: Requires `require_permission(PermissionAction.MANAGE_DB_USERS)`.
- **Path Params**: `connection_id: UUID`
- **Request Body** (`UpdateConnectionAssignmentRequest`):
```json
{
  "assigned_expert_id": "uuid | null",
  "assigned_expert_name": "string (max 255) | null",
  "assigned_at": "datetime (ISO-8601) | null"
}
```
- **Behavior**:
  - If `assigned_expert_id` is provided, look up user in `users` (404 if missing); if `assigned_expert_name` is omitted/empty, populate from user's `full_name` or `username`.
  - If both `assigned_expert_id` and `assigned_expert_name` are `null`/blank, clear `assigned_expert_id`, `assigned_expert_name`, and `assigned_at` to `null`.
  - If an expert is assigned and `assigned_at` is `null`, default `assigned_at` to current UTC timestamp.
  - Emit `AuditLog` (`action="UPDATE_DB_EXPERT_ASSIGNMENT"`, `entity_type=EntityType.DATABASE`, `entity_id=connection_id`, `diff_jsonb={"old": ..., "new": ...}`) in the same DB transaction.
- **Response `200 OK`** (`ConnectionAssignmentResponse`):
```json
{
  "connection_id": "uuid",
  "assigned_expert_id": "uuid | null",
  "assigned_expert_name": "string | null",
  "assigned_at": "2026-12-13T10:00:00Z | null"
}
```

---

## 3. `PATCH /api/v1/connections/{connection_id}/db-users/{db_username}/description`

- **Auth & RBAC**: Requires `require_permission(PermissionAction.MANAGE_DB_USERS)`.
- **Path Params**:
  - `connection_id: UUID`
  - `db_username: str` (non-empty, max 255 chars)
- **Request Body** (`UpdateDbUserDescriptionRequest`):
```json
{
  "description": "string | null"
}
```
- **Behavior**:
  - Verify `DatabaseConnection` exists (404 if missing).
  - Read existing `db_user_annotations.description` (if any) for `old` diff.
  - Upsert `db_user_annotations` on `(connection_id, db_username)` with `description`, `updated_by_id = user_ctx.user_id`, `updated_at = clock_timestamp()`.
  - Emit `AuditLog` (`action="UPDATE_DB_USER_DESCRIPTION"`, `entity_type=EntityType.DATABASE`, `entity_id=connection_id`, `diff_jsonb={"db_username": db_username, "old": {"description": old_desc}, "new": {"description": new_desc}}`) in the same DB transaction.
- **Response `200 OK`** (`DbUserDescriptionResponse`):
```json
{
  "connection_id": "uuid",
  "db_username": "etl_reader",
  "description": "حساب سرویس ETL شبانه | null",
  "updated_by_id": "uuid | null",
  "updated_at": "2026-12-13T10:05:00Z"
}
```

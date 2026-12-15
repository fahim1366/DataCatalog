# Contract: Centralized RBAC Route Matrix

**Feature**: `003-enterprise-hardening-scale` (FR-001 – FR-005, SC-001)  
**Base Prefix**: `/api/v1`

Every endpoint MUST use centralized `require_permission(PermissionAction.<X>)` (which evaluates `user_rule_matches(user_ctx)` across `user_id`, `group_id`, `role_id` with `DENY`-overrides-`ALLOW` precedence and `is_superadmin` bypass) and/or SQL-pushed `build_table_rbac_filter(user_ctx, PermissionAction.VIEW_METADATA)` (using `category_closure` instead of `WITH RECURSIVE`). Hardcoded role-name checks (`"admin"`, `"steward"`, etc.) and local `require_*` duplicates are removed.

---

## 1. Security & Governance Endpoints

| Router File | Method & Path | Current Guard | Target Guard (003) | Notes |
|---|---|---|---|---|
| `permissions.py` | `POST /permissions` | `get_current_user` | `require_permission(MANAGE_ROLES)` | Write `AuditLog` in same tx |
| `permissions.py` | `DELETE /permissions/{rule_id}` | `get_current_user` | `require_permission(MANAGE_ROLES)` | Write `AuditLog` in same tx |
| `permissions.py` | `GET /permissions` | `get_current_user` | `require_permission(MANAGE_ROLES)` | Paginated (`limit <= 200`) |
| `permissions.py` | `GET /permissions/roles/{role_id}` | `get_current_user` | `require_permission(MANAGE_ROLES)` | — |
| `permissions.py` | `GET /permissions/check` | `get_current_user` | `get_current_user` | Self-check for caller `user_ctx` |
| `ingestion.py` | `POST /ingestion/bulk` | `get_current_user` | `require_permission(MANAGE_CONNECTIONS)` | Bulk upsert + `AuditLog` |
| `users.py` | `GET /users`, `GET /users/{id}`, `/details`, `/groups`, `/permissions`, `/effective-permissions`, `/activity`, `/databases` | `get_current_user` | `require_permission(MANAGE_USERS)` | Replace local `require_manage_users` |
| `users.py` | `POST /users`, `PUT /users/{id}`, `PATCH /users/{id}/status`, `DELETE /users/{id}`, `POST /users/{id}/reset-password`, `PUT /users/{id}/roles`, `/groups`, `/databases`, `POST /users/{id}/permissions/bulk`, `DELETE /users/{id}/permissions/{rule_id}` | local `require_manage_users` | `require_permission(MANAGE_USERS)` | Setting `is_superadmin=True` additionally requires `user_ctx.is_superadmin` |
| `roles.py` | `GET /roles`, `GET /roles/permissions-registry`, `GET /roles/{id}`, `/users`, `/permissions` | `get_current_user` | `require_permission(MANAGE_ROLES)` | Replace local `require_manage_roles` |
| `roles.py` | `POST /roles`, `PUT /roles/{id}`, `DELETE /roles/{id}`, `PUT /roles/{id}/permissions` | local `require_manage_roles` | `require_permission(MANAGE_ROLES)` | — |
| `groups.py` | `GET /groups`, `GET /groups/{id}`, `/members`, `/roles`, `/permissions` | `get_current_user` | `require_permission(MANAGE_USERS)` | — |
| `groups.py` | `POST /groups`, `PUT /groups/{id}`, `DELETE /groups/{id}`, `PUT /groups/{id}/members`, `POST/DELETE /groups/{id}/members/{user_id}`, `PUT /groups/{id}/roles`, `POST /groups/{id}/permissions/bulk` | `user_ctx.is_superadmin` | `require_permission(MANAGE_USERS)` (or `MANAGE_ROLES` for `/roles` & `/permissions/bulk`) | Remove hardcoded `is_superadmin`-only check |
| `audit_logs.py` | `GET /audit-logs`, `GET /audit/logs`, `GET /audit` | local `require_view_audit_logs_permission` (missing `group_id`) | `require_permission(VIEW_AUDIT_LOGS)` | Unified User + Group + Role |
| `tags.py` | `GET /tags` | `get_current_user` | `get_current_user` | Read-only tag taxonomy |
| `tags.py` | `POST /tags`, `PUT /tags/{id}`, `DELETE /tags/{id}`, `POST /tags/bulk-assign` | local `require_manage_tags_permission` (missing `user_id` & `group_id`) | `require_permission(MANAGE_TAGS)` | Unified User + Group + Role |
| `auth.py` | `resolve_effective_permissions()` | Hardcoded role-name strings (`STEWARD`, `ANALYST`, `ADMIN`) | Query `PermissionRule` via `user_rule_matches(user_ctx)` with `DENY` precedence | `is_superadmin` returns all `PermissionAction`s |

---

## 2. Sensitive Table & Catalog Metadata Endpoints

| Router File | Method & Path | Current Guard | Target Guard (003) |
|---|---|---|---|
| `versions.py` | `GET /tables/{table_id}/versions` | `get_current_user` | `build_table_rbac_filter(user_ctx, VIEW_METADATA)` (404/403 if denied) |
| `versions.py` | `GET /tables/{table_id}/versions/compare` | `get_current_user` | `build_table_rbac_filter(user_ctx, VIEW_METADATA)` |
| `statistics.py` | `GET /tables/{table_id}/statistics` | `get_current_user` | `build_table_rbac_filter(user_ctx, VIEW_METADATA)` |
| `drift.py` | `GET /tables/{table_id}/drift` | `get_current_user` | `build_table_rbac_filter(user_ctx, VIEW_METADATA)` |
| `tables.py` | `GET /tables/{table_id}/change-logs` | `get_current_user` | `build_table_rbac_filter(user_ctx, VIEW_METADATA)` |
| `tables.py` | `GET /catalog/objects` & `GET /tables/catalog/objects` | `CatalogRoutine` unfiltered | Push schema/connection RBAC (`PermissionRule` with `DENY` precedence across `GLOBAL`, `DATABASE`, `SCHEMA` via `user_rule_matches(user_ctx)`) onto `CatalogRoutine` query |
| `reports.py` | `GET /reports/export` | `require_reports_permission` only | `require_permission(EXPORT_REPORTS)` + `build_table_rbac_filter(user_ctx, VIEW_METADATA)` inside export worker |
| `connections.py` | `POST /connections`, `PUT /connections/{id}`, `POST /connections/{id}/test`, `POST /connections/{id}/sync`, `POST /connections/discover-databases`, `POST /connections/test-unsaved` | `MANAGE_CONNECTIONS` (missing SSRF on create/update/test/sync) | `require_permission(MANAGE_CONNECTIONS)` + `_validate_target_host(host)` |

---

## 3. Unauthenticated Probes

| File | Method & Path | Auth | Behavior |
|---|---|---|---|
| `main.py` | `GET /health/live` | None | Always `200 {"status": "alive"}` if process responds |
| `main.py` | `GET /health/ready` | None | Checks PostgreSQL (`SELECT 1`) + Redis (`PING`); `200` if both up, `503` if either down |

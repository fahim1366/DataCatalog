# Contract: Keyset-Paginated Tree Endpoints

**Feature**: `003-enterprise-hardening-scale` (FR-014, SC-006)

---

## 1. Physical Table Tree (`GET /api/v1/tables/tree/physical`)

### Query Parameters
- `parent_id`: `Optional[UUID]` (omitted at root level; `connection_id` when `node_type=schema`; `schema_id` when `node_type=table`)
- `node_type`: `Optional[Literal["connection", "schema", "table"]]` (defaults to `"connection"` when `parent_id` is omitted)
- `cursor`: `Optional[str]` (opaque base64url-encoded JSON `{"sort": "<name>", "id": "<uuid>"}`)
- `limit`: `int = Query(50, ge=1, le=200)`
- Optional filters at `connection` level: `search`, `engine_type`, `host`, `owner`, `is_active`

### Response (`200 OK`)
```json
{
  "items": [
    {
      "id": "uuid",
      "node_type": "connection | schema | table",
      "name": "string",
      "parent_id": "uuid | null",
      "has_children": true,
      "child_count": 12,
      "metadata": {
        "engine_type": "POSTGRESQL",
        "table_type": "BASE TABLE",
        "row_count_estimate": 150000,
        "column_count": 24
      }
    }
  ],
  "next_cursor": "eyJzb3J0IjoiY3VzdG9tZXJzIiwiaWQiOiIuLi4ifQ==",
  "has_more": true
}
```

### RBAC & Query Rules
- One hierarchy level per request; never loads all connections/schemas/tables at once.
- Keyset predicate: `WHERE (name, id) > (:cursor_sort, :cursor_id) ORDER BY name ASC, id ASC LIMIT :limit + 1`.
- `node_type == "table"` applies `build_table_rbac_filter(user_ctx, PermissionAction.VIEW_METADATA)`.
- `node_type == "connection"` and `"schema"` filter out `DELETED` entities and only return nodes containing at least one authorized table (or connection/schema `ALLOW` rule) via `EXISTS`.

---

## 2. Category Tree (`GET /api/v1/categories/tree`)

### Query Parameters
- `parent_id`: `Optional[UUID]` (omitted for root categories where `parent_id IS NULL`)
- `node_type`: `Optional[Literal["category", "items"]]` (defaults to `"category"`; `"items"` returns assigned tables/databases under `parent_id`)
- `cursor`: `Optional[str]` (opaque base64url-encoded JSON `{"sort": "<name>", "id": "<uuid>"}`)
- `limit`: `int = Query(50, ge=1, le=200)`

### Response (`200 OK`)
```json
{
  "items": [
    {
      "id": "uuid",
      "node_type": "category | table | database",
      "name": "string",
      "parent_id": "uuid | null",
      "has_children": true,
      "child_count": 8,
      "metadata": {
        "status": "ACTIVE",
        "schema_name": "public",
        "connection_name": "core-pg"
      }
    }
  ],
  "next_cursor": null,
  "has_more": false
}
```

### RBAC & Query Rules
- Filters `Category.status == "ACTIVE"`.
- Assigned tables enforce `build_table_rbac_filter(user_ctx, PermissionAction.VIEW_METADATA)` using `category_closure`.
- Keyset predicate `(name, id) > (:cursor_sort, :cursor_id) ORDER BY name ASC, id ASC LIMIT :limit + 1`.

# Data Model: Database User Governance & Monitoring Enhancements

**Feature**: `004-db-user-governance` | **Date**: 2026-12-13

## 1. Entity Changes

### `DatabaseConnection` (table: `database_connections` — extended)
Existing table in `backend/src/models/connections.py`. Add governance columns:

| Column | Type | Nullable | Constraints / Default | Description |
|--------|------|----------|-----------------------|-------------|
| `assigned_expert_id` | `UUID(as_uuid=True)` | Yes | `ForeignKey("users.id", ondelete="SET NULL")`, indexed | Optional link to responsible catalog user |
| `assigned_expert_name` | `VARCHAR(255)` | Yes | `None` | Display name of responsible expert (auto-populated or custom) |
| `assigned_at` | `TIMESTAMPTZ` | Yes | `None` | Timestamp when the expert was assigned |

Relationships:
- `assigned_expert`: optional `User` relationship (`foreign_keys=[assigned_expert_id]`).
- `user_annotations`: `List[DbUserAnnotation]` relationship (`cascade="all, delete-orphan"`).

### `DbUserAnnotation` (table: `db_user_annotations` — new)
New SQLAlchemy model in `backend/src/models/connections.py` (or dedicated `db_user_annotations.py` imported in `models/__init__.py`):

| Column | Type | Nullable | Constraints / Default | Description |
|--------|------|----------|-----------------------|-------------|
| `id` | `UUID(as_uuid=True)` | No | `PRIMARY KEY`, default `uuid.uuid4` | Surrogate primary key |
| `connection_id` | `UUID(as_uuid=True)` | No | `ForeignKey("database_connections.id", ondelete="CASCADE")`, indexed | Target database connection |
| `db_username` | `VARCHAR(255)` | No | Part of `UNIQUE (connection_id, db_username)` | Live database username/role name |
| `description` | `TEXT` | Yes | `None` | Governance note explaining account purpose/owner |
| `updated_by_id` | `UUID(as_uuid=True)` | Yes | `ForeignKey("users.id", ondelete="SET NULL")` | Catalog user who last updated the note |
| `updated_at` | `TIMESTAMPTZ` | No | `server_default=text("clock_timestamp()")` | Last update timestamp |

Constraints & Indexes:
- `uq_db_user_annotations_conn_user`: `UNIQUE (connection_id, db_username)`
- `ix_db_user_annotations_connection_id`: index on `connection_id` for fast lookup when enriching `GET /db-users`

### `AuditLog` (table: `audit_logs` — existing)
No schema change required. Uses existing `EntityType.DATABASE` (`entity_id = connection_id`) with two new action strings:
- `UPDATE_DB_EXPERT_ASSIGNMENT`
- `UPDATE_DB_USER_DESCRIPTION`

## 2. Alembic Migration (`017_db_user_governance.py`)
- **Revision ID**: `017_db_user_governance`
- **Down Revision**: `016_desc_and_bilingual_search`
- **Upgrade**:
  1. `op.add_column("database_connections", ...)` for `assigned_expert_id`, `assigned_expert_name`, `assigned_at` + FK `fk_database_connections_assigned_expert_id` (`ON DELETE SET NULL`) + index.
  2. `op.create_table("db_user_annotations", ...)` with `UNIQUE (connection_id, db_username)` and `connection_id` index.
- **Downgrade**:
  1. `op.drop_table("db_user_annotations")`
  2. Drop index, FK constraint, and columns `assigned_at`, `assigned_expert_name`, `assigned_expert_id` from `database_connections`.

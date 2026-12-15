"""embeddings audit default and jobs

Revision ID: 014_embeddings_audit_default_and_jobs
Revises: 010_add_ai_suggestions
Create Date: 2026-12-13 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "014_emb_audit_def_jobs"
down_revision: Union[str, Sequence[str], None] = "010_add_ai_suggestions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()

    # 1. Extension & catalog_table_embeddings (FR-010)
    has_vector = (
        conn.execute(
            sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector';")
        ).scalar_one_or_none()
        is not None
    )

    if has_vector:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
        op.execute(
            """
            CREATE TABLE IF NOT EXISTS catalog_table_embeddings (
                table_id UUID PRIMARY KEY REFERENCES catalog_tables(id) ON DELETE CASCADE,
                content_hash VARCHAR(64) NOT NULL,
                document_text TEXT NOT NULL,
                embedding_jsonb JSONB NOT NULL DEFAULT '[]'::jsonb,
                embedding_vec vector(1024) NULL,
                model_name VARCHAR(100) NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
            );
            """
        )
        # Ensure embedding_vec is typed vector(1024) even if previously created as untyped vector
        col_type = conn.execute(
            sa.text(
                "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                "WHERE attrelid = 'catalog_table_embeddings'::regclass AND attname = 'embedding_vec';"
            )
        ).scalar_one_or_none()
        if col_type is None:
            op.execute("ALTER TABLE catalog_table_embeddings ADD COLUMN embedding_vec vector(1024) NULL;")
        elif col_type != "vector(1024)":
            op.execute(
                "ALTER TABLE catalog_table_embeddings ALTER COLUMN embedding_vec TYPE vector(1024) "
                "USING embedding_vec::vector(1024);"
            )

        op.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_catalog_table_embeddings_vec_hnsw
            ON catalog_table_embeddings USING hnsw (embedding_vec vector_cosine_ops)
            WITH (m = 16, ef_construction = 64);
            """
        )
    else:
        op.execute(
            """
            CREATE TABLE IF NOT EXISTS catalog_table_embeddings (
                table_id UUID PRIMARY KEY REFERENCES catalog_tables(id) ON DELETE CASCADE,
                content_hash VARCHAR(64) NOT NULL,
                document_text TEXT NOT NULL,
                embedding_jsonb JSONB NOT NULL DEFAULT '[]'::jsonb,
                embedding_vec TEXT NULL,
                model_name VARCHAR(100) NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
            );
            """
        )
        op.execute("ALTER TABLE catalog_table_embeddings ADD COLUMN IF NOT EXISTS embedding_vec TEXT NULL;")

    # 2. audit_logs DEFAULT partition & 2028 monthly partitions (FR-008)
    op.execute("CREATE TABLE IF NOT EXISTS audit_logs_default PARTITION OF audit_logs DEFAULT;")
    for month in range(1, 13):
        start_month = f"2028-{month:02d}-01"
        if month < 12:
            end_month = f"2028-{month + 1:02d}-01"
        else:
            end_month = "2029-01-01"
        part_name = f"audit_logs_y2028m{month:02d}"
        op.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {part_name}
            PARTITION OF audit_logs
            FOR VALUES FROM ('{start_month}') TO ('{end_month}');
            """
        )

    # 3. async_jobs table (FR-012, FR-013)
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'async_job_type_enum') THEN
                CREATE TYPE async_job_type_enum AS ENUM ('CATALOG_EXPORT', 'AI_DESCRIPTION_GEN');
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_type WHERE typname = 'async_job_status_enum') THEN
                CREATE TYPE async_job_status_enum AS ENUM ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'EXPIRED');
            END IF;
        END$$;
        """
    )

    op.create_table(
        "async_jobs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("uuid_generate_v4()"),
        ),
        sa.Column(
            "job_type",
            postgresql.ENUM("CATALOG_EXPORT", "AI_DESCRIPTION_GEN", name="async_job_type_enum", create_type=False),
            nullable=False,
        ),
        sa.Column(
            "status",
            postgresql.ENUM(
                "PENDING",
                "RUNNING",
                "COMPLETED",
                "FAILED",
                "EXPIRED",
                name="async_job_status_enum",
                create_type=False,
            ),
            nullable=False,
            server_default=sa.text("'PENDING'"),
        ),
        sa.Column(
            "created_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "params_json",
            postgresql.JSONB,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("progress_current", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("progress_total", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("result_path", sa.String(length=512), nullable=True),
        sa.Column("result_meta_json", postgresql.JSONB, nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
    )

    op.execute(
        "CREATE INDEX idx_async_jobs_user_created ON async_jobs (created_by_user_id, created_at DESC);"
    )
    op.execute(
        "CREATE INDEX idx_async_jobs_status_expires ON async_jobs (status, expires_at) WHERE status = 'COMPLETED';"
    )


def downgrade() -> None:
    op.drop_index("idx_async_jobs_status_expires", table_name="async_jobs")
    op.drop_index("idx_async_jobs_user_created", table_name="async_jobs")
    op.drop_table("async_jobs")
    op.execute("DROP TYPE IF EXISTS async_job_status_enum;")
    op.execute("DROP TYPE IF EXISTS async_job_type_enum;")

    for month in range(12, 0, -1):
        op.execute(f"DROP TABLE IF EXISTS audit_logs_y2028m{month:02d};")
    op.execute("DROP TABLE IF EXISTS audit_logs_default;")

    op.execute("DROP INDEX IF EXISTS idx_catalog_table_embeddings_vec_hnsw;")
    op.execute("DROP TABLE IF EXISTS catalog_table_embeddings;")

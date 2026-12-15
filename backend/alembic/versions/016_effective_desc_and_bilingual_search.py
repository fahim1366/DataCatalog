"""effective desc and bilingual search

Revision ID: 016_desc_and_bilingual_search
Revises: 015_category_closure_table
Create Date: 2026-12-13 13:00:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "016_desc_and_bilingual_search"
down_revision: Union[str, Sequence[str], None] = "015_category_closure_table"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. IMMUTABLE Persian text normalization function
    op.execute(
        """
        CREATE OR REPLACE FUNCTION normalize_persian_text(input_text TEXT)
        RETURNS TEXT
        LANGUAGE sql
        IMMUTABLE
        PARALLEL SAFE
        AS $$
            SELECT regexp_replace(
                regexp_replace(
                    translate(
                        coalesce(input_text, ''),
                        chr(1610) || chr(1609) || chr(1603) || chr(8204),
                        chr(1740) || chr(1740) || chr(1705) || ' '
                    ),
                    E'[\\u064B-\\u065F\\u0670]', '', 'g'
                ),
                '\\s+', ' ', 'g'
            );
        $$;
        """
    )

    # 2. Rebuild effective_description (APPROVED_FIRST) on catalog_tables & catalog_columns
    op.execute("DROP MATERIALIZED VIEW IF EXISTS mv_metadata_completeness CASCADE;")
    op.execute(
        """
        ALTER TABLE catalog_tables
            DROP COLUMN effective_description,
            ADD COLUMN effective_description TEXT GENERATED ALWAYS AS (
                COALESCE(NULLIF(approved_description, ''), NULLIF(source_description, ''), NULLIF(ai_suggested_description, ''))
            ) STORED;
        """
    )
    op.execute(
        """
        ALTER TABLE catalog_columns
            DROP COLUMN effective_description,
            ADD COLUMN effective_description TEXT GENERATED ALWAYS AS (
                COALESCE(NULLIF(approved_description, ''), NULLIF(source_description, ''), NULLIF(ai_suggested_description, ''))
            ) STORED;
        """
    )

    # 3. Rebuild bilingual search_vector & pg_trgm GIN indexes
    op.execute("DROP INDEX IF EXISTS idx_tables_search_vector_gin;")
    op.execute("DROP INDEX IF EXISTS idx_columns_search_vector_gin;")

    op.execute(
        """
        ALTER TABLE catalog_tables
            DROP COLUMN search_vector,
            ADD COLUMN search_vector TSVECTOR GENERATED ALWAYS AS (
                setweight(to_tsvector('simple', normalize_persian_text(coalesce(name, ''))), 'A') ||
                setweight(to_tsvector('english', coalesce(name, '')), 'A') ||
                setweight(to_tsvector('simple', normalize_persian_text(
                    coalesce(approved_description, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(ai_suggested_description, '') || ' ' || coalesce(owner, '')
                )), 'B') ||
                setweight(to_tsvector('english',
                    coalesce(approved_description, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(ai_suggested_description, '') || ' ' || coalesce(owner, '')
                ), 'B')
            ) STORED;
        """
    )

    op.execute(
        """
        ALTER TABLE catalog_columns
            DROP COLUMN search_vector,
            ADD COLUMN search_vector TSVECTOR GENERATED ALWAYS AS (
                setweight(to_tsvector('simple', normalize_persian_text(coalesce(name, ''))), 'A') ||
                setweight(to_tsvector('english', coalesce(name, '')), 'A') ||
                setweight(to_tsvector('simple', normalize_persian_text(
                    coalesce(data_type, '') || ' ' || coalesce(approved_description, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(ai_suggested_description, '')
                )), 'B') ||
                setweight(to_tsvector('english',
                    coalesce(data_type, '') || ' ' || coalesce(approved_description, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(ai_suggested_description, '')
                ), 'B')
            ) STORED;
        """
    )

    op.execute("CREATE INDEX idx_tables_search_vector_gin ON catalog_tables USING GIN (search_vector);")
    op.execute("CREATE INDEX idx_columns_search_vector_gin ON catalog_columns USING GIN (search_vector);")
    op.execute(
        """
        CREATE INDEX idx_tables_text_trgm_gin ON catalog_tables USING GIN (
            (normalize_persian_text(coalesce(name, '') || ' ' || coalesce(approved_description, '') || ' ' || coalesce(source_description, ''))) gin_trgm_ops
        );
        """
    )
    op.execute(
        """
        CREATE INDEX idx_columns_text_trgm_gin ON catalog_columns USING GIN (
            (normalize_persian_text(coalesce(name, '') || ' ' || coalesce(approved_description, '') || ' ' || coalesce(source_description, ''))) gin_trgm_ops
        );
        """
    )

    op.execute(
        """
        CREATE MATERIALIZED VIEW mv_metadata_completeness AS
        SELECT
            d.id AS connection_id,
            d.name AS database_name,
            COUNT(DISTINCT s.id) AS schema_count,
            COUNT(DISTINCT t.id) AS table_count,
            COUNT(DISTINCT c.id) AS column_count,
            COUNT(DISTINCT t.id) FILTER (WHERE t.effective_description IS NOT NULL AND t.effective_description <> '') AS tables_with_desc,
            COUNT(DISTINCT t.id) FILTER (WHERE t.owner IS NOT NULL AND t.owner <> '') AS tables_with_owner,
            ROUND(
                (COUNT(DISTINCT t.id) FILTER (WHERE t.effective_description IS NOT NULL AND t.effective_description <> '')::numeric /
                 NULLIF(COUNT(DISTINCT t.id), 0)) * 100, 2
            ) AS table_desc_completeness_pct
        FROM database_connections d
        LEFT JOIN schemas s ON s.connection_id = d.id AND s.status != 'DELETED'
        LEFT JOIN catalog_tables t ON t.schema_id = s.id AND t.status != 'DELETED'
        LEFT JOIN catalog_columns c ON c.table_id = t.id AND c.status != 'DELETED'
        GROUP BY d.id, d.name;

        CREATE UNIQUE INDEX IF NOT EXISTS uq_mv_metadata_completeness ON mv_metadata_completeness (connection_id);
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_columns_text_trgm_gin;")
    op.execute("DROP INDEX IF EXISTS idx_tables_text_trgm_gin;")
    op.execute("DROP INDEX IF EXISTS idx_columns_search_vector_gin;")
    op.execute("DROP INDEX IF EXISTS idx_tables_search_vector_gin;")

    op.execute(
        """
        ALTER TABLE catalog_tables
            DROP COLUMN search_vector,
            ADD COLUMN search_vector TSVECTOR GENERATED ALWAYS AS (
                to_tsvector('english', coalesce(name, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(approved_description, '') || ' ' || coalesce(owner, ''))
            ) STORED;
        """
    )
    op.execute(
        """
        ALTER TABLE catalog_columns
            DROP COLUMN search_vector,
            ADD COLUMN search_vector TSVECTOR GENERATED ALWAYS AS (
                to_tsvector('english', coalesce(name, '') || ' ' || coalesce(data_type, '') || ' ' || coalesce(source_description, '') || ' ' || coalesce(approved_description, ''))
            ) STORED;
        """
    )
    op.execute("CREATE INDEX idx_tables_search_vector_gin ON catalog_tables USING GIN (search_vector);")
    op.execute("CREATE INDEX idx_columns_search_vector_gin ON catalog_columns USING GIN (search_vector);")

    op.execute(
        """
        ALTER TABLE catalog_tables
            DROP COLUMN effective_description,
            ADD COLUMN effective_description TEXT GENERATED ALWAYS AS (
                COALESCE(NULLIF(source_description, ''), approved_description)
            ) STORED;
        """
    )
    op.execute(
        """
        ALTER TABLE catalog_columns
            DROP COLUMN effective_description,
            ADD COLUMN effective_description TEXT GENERATED ALWAYS AS (
                COALESCE(NULLIF(source_description, ''), approved_description)
            ) STORED;
        """
    )
    op.execute("DROP FUNCTION IF EXISTS normalize_persian_text(TEXT);")

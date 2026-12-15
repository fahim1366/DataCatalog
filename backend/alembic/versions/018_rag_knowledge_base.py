"""rag knowledge base tables and indexes

Revision ID: 018_rag_knowledge_base
Revises: 017_db_user_governance
Create Date: 2026-12-13 23:10:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "018_rag_knowledge_base"
down_revision: Union[str, Sequence[str], None] = "017_db_user_governance"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()

    # 1. Extend entity_type_enum for immutable audit logging of knowledge documents
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE entity_type_enum ADD VALUE IF NOT EXISTS 'KNOWLEDGE_DOCUMENT';")

    # 2. Create knowledge_documents table
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS knowledge_documents (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            title VARCHAR(255) NOT NULL,
            filename VARCHAR(255) NOT NULL,
            mime_type VARCHAR(100) NOT NULL,
            file_size_bytes BIGINT NOT NULL,
            sha256_hash VARCHAR(64) NOT NULL,
            storage_path VARCHAR(512) NOT NULL,
            scope_type VARCHAR(20) NOT NULL,
            scope_id UUID NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
            chunk_count INTEGER NOT NULL DEFAULT 0,
            error_message TEXT NULL,
            uploaded_by_id UUID NULL REFERENCES users(id) ON DELETE SET NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
            CONSTRAINT ck_knowledge_documents_scope_type CHECK (
                scope_type IN ('GLOBAL', 'DATABASE', 'SCHEMA', 'CATEGORY')
            ),
            CONSTRAINT ck_knowledge_documents_status CHECK (
                status IN ('PENDING', 'INDEXING', 'READY', 'FAILED')
            ),
            CONSTRAINT ck_knowledge_documents_global_scope_id CHECK (
                (scope_type = 'GLOBAL' AND scope_id IS NULL) OR
                (scope_type <> 'GLOBAL' AND scope_id IS NOT NULL)
            )
        );
        """
    )

    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_documents_scope_hash
        ON knowledge_documents (
            scope_type,
            COALESCE(scope_id, '00000000-0000-0000-0000-000000000000'::uuid),
            sha256_hash
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_knowledge_documents_scope ON knowledge_documents (scope_type, scope_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_knowledge_documents_status ON knowledge_documents (status);"
    )

    # 3. Create knowledge_document_chunks table (pgvector HNSW when available, TEXT fallback otherwise)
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
            CREATE TABLE IF NOT EXISTS knowledge_document_chunks (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                document_id UUID NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
                chunk_index INTEGER NOT NULL,
                page_number INTEGER NULL,
                content_text TEXT NOT NULL,
                embedding_jsonb JSONB NOT NULL DEFAULT '[]'::jsonb,
                embedding_vec vector(1024) NULL,
                search_vector TSVECTOR GENERATED ALWAYS AS (
                    to_tsvector('simple', normalize_persian_text(coalesce(content_text, ''))) ||
                    to_tsvector('english', coalesce(content_text, ''))
                ) STORED
            );
            """
        )
        op.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_vec_hnsw
            ON knowledge_document_chunks USING hnsw (embedding_vec vector_cosine_ops)
            WITH (m = 16, ef_construction = 64);
            """
        )
    else:
        op.execute(
            """
            CREATE TABLE IF NOT EXISTS knowledge_document_chunks (
                id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                document_id UUID NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
                chunk_index INTEGER NOT NULL,
                page_number INTEGER NULL,
                content_text TEXT NOT NULL,
                embedding_jsonb JSONB NOT NULL DEFAULT '[]'::jsonb,
                embedding_vec TEXT NULL,
                search_vector TSVECTOR GENERATED ALWAYS AS (
                    to_tsvector('simple', normalize_persian_text(coalesce(content_text, ''))) ||
                    to_tsvector('english', coalesce(content_text, ''))
                ) STORED
            );
            """
        )

    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_knowledge_chunks_doc_idx
        ON knowledge_document_chunks (document_id, chunk_index);
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_search_vector_gin
        ON knowledge_document_chunks USING gin (search_vector);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS knowledge_document_chunks CASCADE;")
    op.execute("DROP TABLE IF EXISTS knowledge_documents CASCADE;")

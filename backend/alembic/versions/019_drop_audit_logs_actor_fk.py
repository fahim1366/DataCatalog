"""drop audit_logs actor_id foreign key to allow user deletion with immutable audit_logs

Revision ID: 019_drop_audit_logs_actor_fk
Revises: 018_rag_knowledge_base
Create Date: 2026-12-15 17:10:00.000000

"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "019_drop_audit_logs_actor_fk"
down_revision: Union[str, None] = "018_rag_knowledge_base"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE audit_logs DROP CONSTRAINT IF EXISTS audit_logs_actor_id_fkey;"
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'audit_logs_actor_id_fkey'
            ) THEN
                ALTER TABLE audit_logs
                    ADD CONSTRAINT audit_logs_actor_id_fkey
                    FOREIGN KEY (actor_id) REFERENCES users(id) ON DELETE SET NULL;
            END IF;
        END$$;
        """
    )

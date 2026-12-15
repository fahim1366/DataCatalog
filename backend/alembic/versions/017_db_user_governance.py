"""db user governance metadata and annotations

Revision ID: 017_db_user_governance
Revises: 016_desc_and_bilingual_search
Create Date: 2026-12-13 22:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "017_db_user_governance"
down_revision: Union[str, Sequence[str], None] = "016_desc_and_bilingual_search"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "database_connections",
        sa.Column("assigned_expert_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "database_connections",
        sa.Column("assigned_expert_name", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "database_connections",
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_database_connections_assigned_expert_id",
        "database_connections",
        "users",
        ["assigned_expert_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_database_connections_assigned_expert_id",
        "database_connections",
        ["assigned_expert_id"],
        unique=False,
    )

    op.create_table(
        "db_user_annotations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("db_username", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("updated_by_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["database_connections.id"],
            name="fk_db_user_annotations_connection_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_id"],
            ["users.id"],
            name="fk_db_user_annotations_updated_by_id",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint(
            "connection_id",
            "db_username",
            name="uq_db_user_annotations_conn_user",
        ),
    )
    op.create_index(
        "ix_db_user_annotations_connection_id",
        "db_user_annotations",
        ["connection_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_db_user_annotations_connection_id", table_name="db_user_annotations")
    op.drop_table("db_user_annotations")
    op.drop_index(
        "ix_database_connections_assigned_expert_id",
        table_name="database_connections",
    )
    op.drop_constraint(
        "fk_database_connections_assigned_expert_id",
        "database_connections",
        type_="foreignkey",
    )
    op.drop_column("database_connections", "assigned_at")
    op.drop_column("database_connections", "assigned_expert_name")
    op.drop_column("database_connections", "assigned_expert_id")

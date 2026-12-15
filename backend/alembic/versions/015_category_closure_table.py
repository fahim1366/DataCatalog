"""category closure table

Revision ID: 015_category_closure_table
Revises: 014_emb_audit_def_jobs
Create Date: 2026-12-13 12:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "015_category_closure_table"
down_revision: Union[str, Sequence[str], None] = "014_emb_audit_def_jobs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "category_closure",
        sa.Column(
            "ancestor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("categories.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "descendant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("categories.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.CheckConstraint("depth >= 0", name="ck_category_closure_depth_non_negative"),
    )

    op.create_index(
        "idx_category_closure_descendant_ancestor",
        "category_closure",
        ["descendant_id", "ancestor_id"],
    )
    op.create_index(
        "idx_category_closure_ancestor_depth",
        "category_closure",
        ["ancestor_id", "depth", "descendant_id"],
    )

    op.execute(
        """
        WITH RECURSIVE tree AS (
            SELECT id AS ancestor_id, id AS descendant_id, 0 AS depth
            FROM categories
            UNION ALL
            SELECT t.ancestor_id, c.id AS descendant_id, t.depth + 1
            FROM categories c
            JOIN tree t ON c.parent_id = t.descendant_id
        )
        INSERT INTO category_closure (ancestor_id, descendant_id, depth)
        SELECT ancestor_id, descendant_id, depth FROM tree
        ON CONFLICT (ancestor_id, descendant_id) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.drop_index("idx_category_closure_ancestor_depth", table_name="category_closure")
    op.drop_index("idx_category_closure_descendant_ancestor", table_name="category_closure")
    op.drop_table("category_closure")

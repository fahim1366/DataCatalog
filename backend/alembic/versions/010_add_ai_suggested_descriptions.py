"""Add ai_suggested_descriptions JSONB column to catalog_columns

Revision ID: 010_add_ai_suggestions
Revises: 009_add_fk_target_columns
Create Date: 2026-12-08
"""
from typing import Sequence, Union
from alembic import op

revision: str = '010_add_ai_suggestions'
down_revision: Union[str, None] = '009_add_fk_target_columns'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute('ALTER TABLE catalog_columns ADD COLUMN IF NOT EXISTS ai_suggested_descriptions JSONB')


def downgrade() -> None:
    op.execute('ALTER TABLE catalog_columns DROP COLUMN IF EXISTS ai_suggested_descriptions')

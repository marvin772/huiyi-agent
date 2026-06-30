"""add notes to todos

Revision ID: 20260625_0011
Revises: 20260623_0010
Create Date: 2026-06-25
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20260625_0011"
down_revision: Union[str, None] = "20260623_0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("todos", sa.Column("notes", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("todos", "notes")

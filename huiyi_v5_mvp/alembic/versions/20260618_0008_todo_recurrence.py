"""add recurrence to todos

Revision ID: 20260618_0008
Revises: 20260618_0007
Create Date: 2026-06-18
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20260618_0008"
down_revision: Union[str, None] = "20260618_0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("todos", sa.Column("recurrence", sa.String(length=10), nullable=True))


def downgrade() -> None:
    op.drop_column("todos", "recurrence")

"""add scheduled_start/scheduled_end to todos (calendar)

Revision ID: 20260618_0007
Revises: 20260618_0006
Create Date: 2026-06-18
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20260618_0007"
down_revision: Union[str, None] = "20260618_0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("todos", sa.Column("scheduled_start", sa.DateTime(), nullable=True))
    op.add_column("todos", sa.Column("scheduled_end", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("todos", "scheduled_end")
    op.drop_column("todos", "scheduled_start")

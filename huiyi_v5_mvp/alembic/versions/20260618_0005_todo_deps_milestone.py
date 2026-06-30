"""add depends_on and is_milestone to todos

Revision ID: 20260618_0005
Revises: 20260618_0004
Create Date: 2026-06-18
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20260618_0005"
down_revision: Union[str, None] = "20260618_0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("todos", sa.Column("depends_on", sa.Text(), nullable=True))
    op.add_column("todos", sa.Column("is_milestone", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("todos", "is_milestone")
    op.drop_column("todos", "depends_on")

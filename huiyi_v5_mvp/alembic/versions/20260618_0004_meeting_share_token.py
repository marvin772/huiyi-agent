"""add share_token to meetings

Revision ID: 20260618_0004
Revises: 20260617_0003
Create Date: 2026-06-18
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20260618_0004"
down_revision: Union[str, None] = "20260617_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("meetings", sa.Column("share_token", sa.String(length=64), nullable=True))
    op.create_index(op.f("ix_meetings_share_token"), "meetings", ["share_token"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_meetings_share_token"), table_name="meetings")
    op.drop_column("meetings", "share_token")

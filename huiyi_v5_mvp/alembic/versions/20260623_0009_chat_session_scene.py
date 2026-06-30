"""add scene to chat_sessions

Revision ID: 20260623_0009
Revises: 20260618_0008
Create Date: 2026-06-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20260623_0009"
down_revision: Union[str, None] = "20260618_0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("chat_sessions", sa.Column("scene", sa.String(length=20), nullable=True))
    op.create_index("ix_chat_sessions_scene", "chat_sessions", ["scene"])


def downgrade() -> None:
    op.drop_index("ix_chat_sessions_scene", table_name="chat_sessions")
    op.drop_column("chat_sessions", "scene")

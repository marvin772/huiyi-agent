"""add review schedule fields to knowledge_entries

Revision ID: 20260618_0006
Revises: 20260618_0005
Create Date: 2026-06-18
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20260618_0006"
down_revision: Union[str, None] = "20260618_0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("knowledge_entries", sa.Column("review_stage", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("knowledge_entries", sa.Column("next_review_at", sa.DateTime(), nullable=True))
    op.add_column("knowledge_entries", sa.Column("last_reviewed_at", sa.DateTime(), nullable=True))
    op.create_index(op.f("ix_knowledge_entries_next_review_at"), "knowledge_entries", ["next_review_at"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_knowledge_entries_next_review_at"), table_name="knowledge_entries")
    op.drop_column("knowledge_entries", "last_reviewed_at")
    op.drop_column("knowledge_entries", "next_review_at")
    op.drop_column("knowledge_entries", "review_stage")

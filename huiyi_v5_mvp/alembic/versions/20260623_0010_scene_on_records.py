"""add scene to meetings / todos / knowledge_entries (scene isolation)

Revision ID: 20260623_0010
Revises: 20260623_0009
Create Date: 2026-06-23
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20260623_0010"
down_revision: Union[str, None] = "20260623_0009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("meetings", sa.Column("scene", sa.String(length=20), nullable=True))
    op.create_index("ix_meetings_scene", "meetings", ["scene"])
    op.add_column("todos", sa.Column("scene", sa.String(length=20), nullable=True))
    op.create_index("ix_todos_scene", "todos", ["scene"])
    op.add_column("knowledge_entries", sa.Column("scene", sa.String(length=20), nullable=True))
    op.create_index("ix_knowledge_entries_scene", "knowledge_entries", ["scene"])
    # 历史回填：lecture=学生，其余=组织；待办跟随会议；无从判断的默认学生
    op.execute("UPDATE knowledge_entries SET scene = CASE WHEN source_type='lecture' THEN 'student' ELSE 'organization' END WHERE scene IS NULL")
    op.execute("UPDATE meetings SET scene = COALESCE((SELECT CASE WHEN k.source_type='lecture' THEN 'student' ELSE 'organization' END FROM knowledge_entries k WHERE k.meeting_id = meetings.id LIMIT 1), 'student') WHERE scene IS NULL")
    op.execute("UPDATE todos SET scene = COALESCE((SELECT m.scene FROM meetings m WHERE m.id = todos.meeting_id), 'student') WHERE scene IS NULL")


def downgrade() -> None:
    op.drop_index("ix_knowledge_entries_scene", table_name="knowledge_entries")
    op.drop_column("knowledge_entries", "scene")
    op.drop_index("ix_todos_scene", table_name="todos")
    op.drop_column("todos", "scene")
    op.drop_index("ix_meetings_scene", table_name="meetings")
    op.drop_column("meetings", "scene")

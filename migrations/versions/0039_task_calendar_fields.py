"""Add calendar scheduling fields to tasks.

Revision ID: 0039_task_calendar_fields
Revises: 0038_ai_orchestration_efficiency
Create Date: 2026-11-12
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0039_task_calendar_fields"
down_revision: Union[str, Sequence[str], None] = "0038_ai_orchestration_efficiency"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_COLUMNS = ("due_end_on", "start_time", "end_time", "category", "description")


def _columns(bind) -> set[str]:
    return {col["name"] for col in sa.inspect(bind).get_columns("tasks")}


def upgrade() -> None:
    bind = op.get_bind()
    existing = _columns(bind)
    for name in NEW_COLUMNS:
        if name not in existing:
            op.add_column("tasks", sa.Column(name, sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    existing = _columns(bind)
    with op.batch_alter_table("tasks") as batch:
        for name in NEW_COLUMNS:
            if name in existing:
                batch.drop_column(name)

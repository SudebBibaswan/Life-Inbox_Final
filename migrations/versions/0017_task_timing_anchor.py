"""Remember the day a task's timing phrase was written, so "tomorrow" never drifts.

Revision ID: 0017_task_timing_anchor
Revises: 0016_item_versions
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0017_task_timing_anchor"
down_revision: Optional[str] = "0016_item_versions"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("tasks")}
    if "timing_anchor" not in columns:
        op.add_column("tasks", sa.Column("timing_anchor", sa.Text(), nullable=True))


def downgrade() -> None:
    raise RuntimeError("Downgrading would drop date provenance. Restore from backup instead.")

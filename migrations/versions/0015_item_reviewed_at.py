"""Add reviewed_at to inbox items so "keep" can reset the dormant-note timer.

Revision ID: 0015_item_reviewed_at
Revises: 0014_item_pinned
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0015_item_reviewed_at"
down_revision: Optional[str] = "0014_item_pinned"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("inbox_items")}
    if "reviewed_at" not in columns:
        op.add_column("inbox_items", sa.Column("reviewed_at", sa.Text(), nullable=True))


def downgrade() -> None:
    raise RuntimeError(
        "Downgrading would drop review dates. Restore from backup instead."
    )

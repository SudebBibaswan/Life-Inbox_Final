"""Keep earlier texts of a note so an edit can be undone.

Revision ID: 0016_item_versions
Revises: 0015_item_reviewed_at
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0016_item_versions"
down_revision: Optional[str] = "0015_item_reviewed_at"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    if "item_versions" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "item_versions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("inbox_items.id"), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_item_versions_item_id", "item_versions", ["item_id"])


def downgrade() -> None:
    raise RuntimeError("Downgrading would drop note history. Restore from backup instead.")

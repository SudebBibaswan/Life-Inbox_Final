"""Add a pinned flag to inbox items so favourite notes stay on top.

Revision ID: 0014_item_pinned
Revises: 0013_user_password_hash

Existing rows are not pinned.
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0014_item_pinned"
down_revision: Optional[str] = "0013_user_password_hash"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("inbox_items")}
    if "pinned" not in columns:
        op.add_column(
            "inbox_items",
            sa.Column("pinned", sa.Integer(), nullable=False, server_default="0"),
        )


def downgrade() -> None:
    raise RuntimeError(
        "Downgrading would drop which notes are pinned. Restore from backup instead."
    )

"""Mark a note outdated when a newer note contradicts it ("the Jaipur trip is cancelled").

Revision ID: 0019_item_outdated
Revises: 0018_user_preferences
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0019_item_outdated"
down_revision: Optional[str] = "0018_user_preferences"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("inbox_items")}
    with op.batch_alter_table("inbox_items") as batch:
        if "outdated_by_item_id" not in columns:
            batch.add_column(sa.Column("outdated_by_item_id", sa.Integer(), nullable=True))
        if "outdated_at" not in columns:
            batch.add_column(sa.Column("outdated_at", sa.Text(), nullable=True))


def downgrade() -> None:
    raise RuntimeError("Downgrading would drop outdated marks. Restore from backup instead.")

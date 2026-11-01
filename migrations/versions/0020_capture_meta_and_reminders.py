"""Page-by-page text of scanned PDFs, image doubts, and a log of reminders the server sent.

Revision ID: 0020_capture_meta_and_reminders
Revises: 0019_item_outdated
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0020_capture_meta_and_reminders"
down_revision: Optional[str] = "0019_item_outdated"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "capture_meta" not in {c["name"] for c in inspector.get_columns("inbox_items")}:
        with op.batch_alter_table("inbox_items") as batch:
            batch.add_column(sa.Column("capture_meta", sa.Text(), nullable=True))
    if "reminder_deliveries" not in inspector.get_table_names():
        op.create_table(
            "reminder_deliveries",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
            sa.Column("reminder_at", sa.Text(), nullable=False),
            sa.Column("channel", sa.Text(), nullable=False),
            sa.Column("status", sa.Text(), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("next_attempt_at", sa.Text(), nullable=True),
            sa.Column("delivered_at", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.UniqueConstraint("task_id", "reminder_at", "channel", name="uq_reminder_delivery_once"),
            sqlite_autoincrement=True,
        )
        op.create_index("ix_reminder_deliveries_owner", "reminder_deliveries", ["owner_user_id"])


def downgrade() -> None:
    raise RuntimeError("Downgrading would drop capture details and the reminder log. Restore from backup instead.")

"""Remember what was last sent to an AI service, so the person can see it (and that it was redacted).

Revision ID: 0021_ai_payload_log
Revises: 0020_capture_meta_and_reminders
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0021_ai_payload_log"
down_revision: Optional[str] = "0020_capture_meta_and_reminders"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    if "ai_payload_log" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "ai_payload_log",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("feature", sa.Text(), nullable=False),
        sa.Column("template", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.Text(), nullable=False),
        sa.Column("chars", sa.Integer(), nullable=False),
        sa.Column("items", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("redactions", sa.Text(), nullable=False),
        sa.Column("preview", sa.Text(), nullable=True),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_ai_payload_log_owner", "ai_payload_log", ["owner_user_id"])


def downgrade() -> None:
    raise RuntimeError("Downgrading would drop the AI send log. Restore from backup instead.")

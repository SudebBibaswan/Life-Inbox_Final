"""Parking status for existing inbox items and persisted focus sessions."""
from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0025_parking_focus"
down_revision: Optional[str] = "0024_chats"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("inbox_items")}
    if "is_parked" not in columns:
        op.add_column("inbox_items", sa.Column("is_parked", sa.Integer(), nullable=False, server_default="0"))
    if "parked_at" not in columns:
        op.add_column("inbox_items", sa.Column("parked_at", sa.Text(), nullable=True))
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "focus_sessions" not in tables:
        op.create_table(
            "focus_sessions",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
            sa.Column("planned_duration_seconds", sa.Integer(), nullable=False),
            sa.Column("elapsed_seconds", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("status", sa.Text(), nullable=False),
            sa.Column("segment_started_at", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("completed_at", sa.Text(), nullable=True),
            sa.CheckConstraint("planned_duration_seconds > 0", name="ck_focus_sessions_duration"),
            sa.CheckConstraint("status IN ('running', 'paused', 'completed', 'cancelled')", name="ck_focus_sessions_status"),
            sqlite_autoincrement=True,
        )
    indexes = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("focus_sessions")}
    if "uq_focus_sessions_one_active_owner" not in indexes:
        op.create_index("uq_focus_sessions_one_active_owner", "focus_sessions", ["owner_user_id"], unique=True,
                        sqlite_where=sa.text("status IN ('running', 'paused')"),
                        postgresql_where=sa.text("status IN ('running', 'paused')"))


def downgrade() -> None:
    op.drop_index("uq_focus_sessions_one_active_owner", table_name="focus_sessions")
    op.drop_table("focus_sessions")
    op.drop_column("inbox_items", "parked_at")
    op.drop_column("inbox_items", "is_parked")

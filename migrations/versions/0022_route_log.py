"""Record which route answered (rules, small model, main model), how long it took, and an estimate of tokens and cost.

Revision ID: 0022_route_log
Revises: 0021_ai_payload_log
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0022_route_log"
down_revision: Optional[str] = "0021_ai_payload_log"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    if "route_log" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "route_log",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("route", sa.Text(), nullable=False),
        sa.Column("intent", sa.Text(), nullable=True),
        sa.Column("ms", sa.Integer(), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Text(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.Text(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_route_log_owner", "route_log", ["owner_user_id"])


def downgrade() -> None:
    raise RuntimeError("Downgrading would drop the route log. Restore from backup instead.")

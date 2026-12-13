"""Things a person asked the assistant to remember ("keep my daily plan to three tasks").

Revision ID: 0018_user_preferences
Revises: 0017_task_timing_anchor
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0018_user_preferences"
down_revision: Optional[str] = "0017_task_timing_anchor"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    if "user_preferences" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "user_preferences",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("pref_key", sa.Text(), nullable=False),
        sa.Column("pref_value", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.UniqueConstraint("owner_user_id", "pref_key", name="uq_user_preferences_owner_key"),
        sqlite_autoincrement=True,
    )


def downgrade() -> None:
    raise RuntimeError("Downgrading would drop saved preferences. Restore from backup instead.")

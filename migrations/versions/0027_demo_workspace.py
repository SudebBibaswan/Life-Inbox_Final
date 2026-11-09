"""Track the records belonging to a safe, removable demo workspace."""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0027_demo_workspace"
down_revision: Optional[str] = "0026_task_timing_timezone"
branch_labels: Optional[str] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    if "demo_workspace_runs" not in sa.inspect(op.get_bind()).get_table_names():
        op.create_table(
            "demo_workspace_runs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("manifest_json", sa.Text(), nullable=False),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
            sa.UniqueConstraint("owner_user_id", name="uq_demo_workspace_run_owner"),
            sqlite_autoincrement=True,
        )


def downgrade() -> None:
    op.drop_table("demo_workspace_runs")

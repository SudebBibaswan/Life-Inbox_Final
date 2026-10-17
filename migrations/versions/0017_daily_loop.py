"""Approved work sessions and durable resume notes, separate from deadlines."""
from alembic import op
import sqlalchemy as sa

revision = "0017_daily_loop"
down_revision = "0016_password_accounts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("work_sessions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("commitment_id", sa.Integer(), sa.ForeignKey("assistant_commitments.id", ondelete="CASCADE"), nullable=False),
        sa.Column("starts_at", sa.Text(), nullable=False),
        sa.Column("timezone_name", sa.Text(), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=False),
        sa.Column("first_step", sa.Text(), nullable=False),
        sa.Column("email_reminder", sa.Integer(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False))
    op.create_index("ix_work_sessions_owner_user_id", "work_sessions", ["owner_user_id"])
    op.create_table("work_progress",
        sa.Column("commitment_id", sa.Integer(), sa.ForeignKey("assistant_commitments.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("stopped_after", sa.Text(), nullable=False),
        sa.Column("next_step", sa.Text(), nullable=False),
        sa.Column("resource_url", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False))
    op.create_index("ix_work_progress_owner_user_id", "work_progress", ["owner_user_id"])


def downgrade():
    op.drop_table("work_progress")
    op.drop_table("work_sessions")

"""Persist per-owner Activity clearing without deleting source records."""
from alembic import op
import sqlalchemy as sa

revision = "0019_activity_history"
down_revision = "0018_personal_capture"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("activity_history",
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("cleared_at", sa.Text(), nullable=False))


def downgrade():
    op.drop_table("activity_history")

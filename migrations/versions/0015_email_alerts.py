"""Opt-in self-email preferences and durable sending limits. No credentials."""
from alembic import op
import sqlalchemy as sa

revision = "0015_email_alerts"
down_revision = "0014_assistant_intelligence"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("email_alert_preferences",
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("address", sa.Text(), nullable=False),
        sa.Column("timezone_name", sa.Text(), nullable=False),
        sa.Column("daily_hour", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Integer(), nullable=False),
        sa.Column("include_titles", sa.Integer(), nullable=False))
    op.create_table("email_alert_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("local_day", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.UniqueConstraint("owner_user_id", "dedupe_key", name="uq_email_alert_delivery"))
    op.create_index("ix_email_alert_deliveries_owner_user_id", "email_alert_deliveries", ["owner_user_id"])


def downgrade():
    op.drop_table("email_alert_deliveries")
    op.drop_table("email_alert_preferences")

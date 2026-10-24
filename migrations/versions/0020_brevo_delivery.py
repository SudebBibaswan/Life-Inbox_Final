"""Extend existing email preferences and receipts with persistent Brevo delivery state."""
from alembic import op
import sqlalchemy as sa

revision = "0020_brevo_delivery"
down_revision = "0019_activity_history"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("email_alert_preferences", sa.Column("provider", sa.Text(), nullable=False, server_default="gmail"))
    for column in (
        sa.Column("provider", sa.Text(), nullable=False, server_default="gmail"),
        sa.Column("due_at", sa.Text()), sa.Column("next_attempt_at", sa.Text()),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("message_id", sa.Text()), sa.Column("error_code", sa.Text()),
        sa.Column("updated_at", sa.Text()),
        sa.Column("payload_json", sa.Text(), nullable=False, server_default="{}"),
    ):
        op.add_column("email_alert_deliveries", column)
    op.create_index("ix_email_due", "email_alert_deliveries", ["provider", "state", "next_attempt_at"])


def downgrade():
    op.drop_index("ix_email_due", table_name="email_alert_deliveries")
    with op.batch_alter_table("email_alert_deliveries") as batch:
        for name in ("provider", "due_at", "next_attempt_at", "attempts", "message_id", "error_code", "updated_at", "payload_json"):
            batch.drop_column(name)
    with op.batch_alter_table("email_alert_preferences") as batch:
        batch.drop_column("provider")

"""Persist reply/lifecycle times and content-free activity; never guess legacy instants."""
from alembic import op
import sqlalchemy as sa

revision = "0022_event_timestamps"
down_revision = "0021_personal_data_version"
branch_labels = None
depends_on = None

ADDED = {
    "assistant_exchanges": ("updated_at", "replied_at"),
    "work_sessions": ("created_at",), "work_progress": ("created_at",),
    "personal_preferences": ("created_at", "updated_at"), "note_categories": ("created_at",),
    "email_alert_preferences": ("created_at", "updated_at"),
    "email_alert_deliveries": ("last_attempt_at", "accepted_at", "delivered_at"),
    "users": ("updated_at",), "password_credentials": ("created_at", "updated_at"),
    "item_insights": ("created_at",), "item_relations": ("updated_at",),
}


def upgrade():
    for table, columns in ADDED.items():
        for name in columns:
            op.add_column(table, sa.Column(name, sa.Text(), nullable=True))
    op.create_table("activity_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("entity_kind", sa.Text(), nullable=False), sa.Column("entity_id", sa.Integer()),
        sa.Column("action", sa.Text(), nullable=False), sa.Column("occurred_at", sa.Text(), nullable=False))
    op.create_index("ix_activity_events_owner_user_id", "activity_events", ["owner_user_id"])


def downgrade():
    op.drop_table("activity_events")
    for table, columns in reversed(list(ADDED.items())):
        for name in reversed(columns):
            op.drop_column(table, name)

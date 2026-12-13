"""Index owner-scoped Home dashboard access paths."""

from alembic import op

revision = "0035_home_dashboard_indexes"
down_revision = "0034_information_extraction"
branch_labels = depends_on = None


def upgrade():
    op.create_index("ix_inbox_items_owner_created", "inbox_items", ["owner_user_id", "created_at"])
    op.create_index("ix_tasks_owner_status_due", "tasks", ["owner_user_id", "status", "due_on"])
    op.create_index("ix_topics_owner_archived_name", "topics", ["owner_user_id", "archived", "name"])


def downgrade():
    op.drop_index("ix_topics_owner_archived_name", table_name="topics")
    op.drop_index("ix_tasks_owner_status_due", table_name="tasks")
    op.drop_index("ix_inbox_items_owner_created", table_name="inbox_items")

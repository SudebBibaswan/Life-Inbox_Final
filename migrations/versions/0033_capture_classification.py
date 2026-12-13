"""Source-versioned capture meaning, separate from user content and corrections."""
from alembic import op
import sqlalchemy as sa

revision = "0033_capture_classification"
down_revision = "0032_engineering_console"
branch_labels = depends_on = None


def upgrade():
    op.create_table("capture_classifications",
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_version", sa.Text(), nullable=False),
        sa.Column("source_modified_at", sa.Text()),
        sa.Column("classification_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("result_json", sa.Text()), sa.Column("result_source_version", sa.Text()), sa.Column("override_json", sa.Text()),
        sa.Column("override_source_version", sa.Text()), sa.Column("corrected_at", sa.Text()), sa.Column("provider", sa.Text()),
        sa.Column("model", sa.Text()), sa.Column("classified_at", sa.Text()),
        sa.Column("error_code", sa.Text()), sa.Column("run_token", sa.Text()),
        sa.Column("processing_started_at", sa.Float()))
    op.create_index("ix_capture_classifications_owner_user_id", "capture_classifications", ["owner_user_id"])


def downgrade():
    op.drop_table("capture_classifications")

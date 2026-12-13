"""Reuse capture understanding persistence; index owner-scoped entity mentions."""
from alembic import op
import sqlalchemy as sa

revision = "0034_information_extraction"
down_revision = "0033_capture_classification"
branch_labels = depends_on = None


def upgrade():
    for name in ("extraction_json", "extraction_source_version", "extraction_status", "extraction_error_code", "extracted_at", "extraction_override_json", "extraction_override_source_version", "extraction_corrected_at", "extraction_provider", "extraction_model", "extraction_anchor_at", "extraction_timezone"):
        op.add_column("capture_classifications", sa.Column(name, sa.Text(), nullable=True))
    op.add_column("capture_classifications", sa.Column("extraction_version", sa.Integer(), nullable=True))
    op.create_table("extracted_mentions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_version", sa.Text(), nullable=False),
        sa.Column("mention_key", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False), sa.Column("name", sa.Text(), nullable=False),
        sa.Column("normalized_name", sa.Text(), nullable=False), sa.Column("canonical_key", sa.Text()),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.UniqueConstraint("item_id", "mention_key", name="uq_extracted_mention_source"))
    op.create_index("ix_extracted_mentions_item_id", "extracted_mentions", ["item_id"])
    op.create_index("ix_extracted_mentions_owner_name", "extracted_mentions", ["owner_user_id", "kind", "normalized_name"])


def downgrade():
    op.drop_table("extracted_mentions")
    for name in ("extraction_version", "extraction_timezone", "extraction_anchor_at", "extraction_model", "extraction_provider", "extraction_corrected_at", "extraction_override_source_version", "extraction_override_json", "extracted_at", "extraction_error_code", "extraction_status", "extraction_source_version", "extraction_json"):
        op.drop_column("capture_classifications", name)

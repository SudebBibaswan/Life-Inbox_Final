"""Persist assistant conversations and reviewed commitments."""
from alembic import op
import sqlalchemy as sa

revision = "0013_assistant"
down_revision = "0012_topics_per_owner_unique"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "assistant_exchanges",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("request_key", sa.Text(), nullable=False),
        sa.Column("user_text", sa.Text(), nullable=False),
        sa.Column("reply_text", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("source_item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="SET NULL")),
        sa.Column("citations_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.UniqueConstraint("owner_user_id", "request_key", name="uq_assistant_request"),
    )
    op.create_index("ix_assistant_exchanges_owner_user_id", "assistant_exchanges", ["owner_user_id"])
    op.create_table(
        "assistant_commitments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("exchange_id", sa.Integer(), sa.ForeignKey("assistant_exchanges.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="SET NULL")),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("context", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("timing_text", sa.Text()),
        sa.Column("due_on", sa.Text()),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.CheckConstraint("status IN ('proposed','open','completed','cancelled')", name="ck_commitment_status"),
        sa.CheckConstraint("kind IN ('commitment','waiting','follow_up')", name="ck_commitment_kind"),
    )
    op.create_index("ix_assistant_commitments_owner_user_id", "assistant_commitments", ["owner_user_id"])


def downgrade():
    op.drop_table("assistant_commitments")
    op.drop_table("assistant_exchanges")

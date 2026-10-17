"""Explicit preferences and user-confirmed note categories."""
from alembic import op
import sqlalchemy as sa

revision = "0018_personal_capture"
down_revision = "0017_daily_loop"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("personal_preferences",
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("preferences_json", sa.Text(), nullable=False))
    op.create_table("note_categories",
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False))
    op.create_index("ix_note_categories_owner_user_id", "note_categories", ["owner_user_id"])


def downgrade():
    op.drop_table("note_categories")
    op.drop_table("personal_preferences")

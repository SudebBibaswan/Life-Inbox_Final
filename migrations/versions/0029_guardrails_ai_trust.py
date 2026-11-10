"""Guardrails upgrade: personal facts with traceable evidence, action approvals, and content hash indexing."""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0029_guardrails_ai_trust"
down_revision: Optional[str] = "0028_system_design_upgrades"
branch_labels: Optional[str] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    # 1. Personal facts table (Evidence-based memory with source lineage)
    if "personal_facts" not in tables:
        op.create_table(
            "personal_facts",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
            sa.Column("source_item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="CASCADE"), nullable=False, index=True),
            sa.Column("fact_key", sa.Text(), nullable=False, index=True),
            sa.Column("fact_value", sa.Text(), nullable=False),
            sa.Column("source_excerpt", sa.Text(), nullable=True),
            sa.Column("source_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("confidence", sa.Text(), nullable=False, server_default="medium"),
            sa.Column("verification_status", sa.Text(), nullable=False, server_default="inferred"),
            sa.Column("extracted_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
            sqlite_autoincrement=True,
        )
        op.create_index(
            "ix_personal_facts_owner_key",
            "personal_facts",
            ["owner_user_id", "fact_key"],
        )

    # 2. Action approvals table (Human approval before consequential actions)
    if "action_approvals" not in tables:
        op.create_table(
            "action_approvals",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
            sa.Column("action_type", sa.Text(), nullable=False),
            sa.Column("action_payload", sa.Text(), nullable=False),
            sa.Column("approval_token", sa.Text(), nullable=False, unique=True),
            sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
            sa.Column("expires_at", sa.Text(), nullable=False),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("executed_at", sa.Text(), nullable=True),
            sqlite_autoincrement=True,
        )

    # 3. Add content_hash column to inbox_items for O(1) duplicate detection
    item_cols = {c["name"] for c in sa.inspect(bind).get_columns("inbox_items")}
    if "content_hash" not in item_cols:
        op.add_column("inbox_items", sa.Column("content_hash", sa.Text(), nullable=True))
        op.create_index("ix_inbox_items_owner_content_hash", "inbox_items", ["owner_user_id", "content_hash"])


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    item_cols = {c["name"] for c in sa.inspect(bind).get_columns("inbox_items")}
    if "content_hash" in item_cols:
        with op.batch_alter_table("inbox_items") as batch_op:
            batch_op.drop_index("ix_inbox_items_owner_content_hash")
            batch_op.drop_column("content_hash")

    if "action_approvals" in tables:
        op.drop_table("action_approvals")

    if "personal_facts" in tables:
        op.drop_index("ix_personal_facts_owner_key", table_name="personal_facts")
        op.drop_table("personal_facts")

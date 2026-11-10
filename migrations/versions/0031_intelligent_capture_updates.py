"""Intelligent capture: contextual note updates table with chronological lineage and ownership."""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0031_intelligent_capture_updates"
down_revision: Optional[str] = "0030_duplicate_prevention"
branch_labels: Optional[str] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    if "item_updates" not in tables:
        op.create_table(
            "item_updates",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "item_id",
                sa.Integer(),
                sa.ForeignKey("inbox_items.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column(
                "owner_user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("update_type", sa.Text(), nullable=False, server_default="update"),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=True),
            sqlite_autoincrement=True,
        )
        op.create_index(
            "ix_item_updates_item_created",
            "item_updates",
            ["item_id", "created_at"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "item_updates" in tables:
        op.drop_index("ix_item_updates_item_created", table_name="item_updates")
        op.drop_table("item_updates")

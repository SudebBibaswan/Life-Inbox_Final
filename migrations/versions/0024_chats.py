"""Ask conversations are kept: a chat and what was said in it, private to its owner.

Revision ID: 0024_chats
Revises: 0023_task_proposals
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0024_chats"
down_revision: Optional[str] = "0023_task_proposals"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "chats" not in tables:
        op.create_table(
            "chats",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("title", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
            sqlite_autoincrement=True,
        )
        op.create_index("ix_chats_owner_updated", "chats", ["owner_user_id", "updated_at"])
    if "chat_messages" not in tables:
        op.create_table(
            "chat_messages",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("chat_id", sa.Integer(), sa.ForeignKey("chats.id", ondelete="CASCADE"), nullable=False),
            sa.Column("role", sa.Text(), nullable=False),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("data_json", sa.Text(), nullable=True),
            sa.Column("outcome", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_chat_messages_role"),
            sqlite_autoincrement=True,
        )
        op.create_index("ix_chat_messages_chat", "chat_messages", ["chat_id"])


def downgrade() -> None:
    op.drop_index("ix_chat_messages_chat", table_name="chat_messages")
    op.drop_table("chat_messages")
    op.drop_index("ix_chats_owner_updated", table_name="chats")
    op.drop_table("chats")

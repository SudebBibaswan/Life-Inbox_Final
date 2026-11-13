"""Store each person's own AI provider key (for example Gemini), encrypted at rest.

A key connected in Settings used to live only in the server's memory, so a restart or a second
server instance lost it. Keys are encrypted with a key derived from the server secret.

Revision ID: 0040_user_ai_keys
Revises: 0039_task_calendar_fields
Create Date: 2026-11-13
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0040_user_ai_keys"
down_revision: Union[str, Sequence[str], None] = "0039_task_calendar_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if "user_ai_keys" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "user_ai_keys",
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("key_ciphertext", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("owner_user_id", "provider"),
    )


def downgrade() -> None:
    if "user_ai_keys" in sa.inspect(op.get_bind()).get_table_names():
        op.drop_table("user_ai_keys")

"""Add a password hash to users for email + password sign-in.

Revision ID: 0013_user_password_hash
Revises: 0012_topics_per_owner_unique

The column is nullable: existing dev-login and Local Owner users have no
password and cannot sign in with one.
"""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0013_user_password_hash"
down_revision: Optional[str] = "0012_topics_per_owner_unique"
branch_labels: Optional[Union[str, Sequence[str]]] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    columns = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("users")}
    if "password_hash" not in columns:
        op.add_column("users", sa.Column("password_hash", sa.Text(), nullable=True))


def downgrade() -> None:
    raise RuntimeError(
        "Downgrading would drop password hashes. Restore from backup instead."
    )

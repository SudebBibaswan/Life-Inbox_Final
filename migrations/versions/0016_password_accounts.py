"""Password accounts with salted hashes and session revocation."""
from alembic import op
import sqlalchemy as sa

revision = "0016_password_accounts"
down_revision = "0015_email_alerts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("password_credentials",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("session_version", sa.Integer(), nullable=False))


def downgrade():
    op.drop_table("password_credentials")

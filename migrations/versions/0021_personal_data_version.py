"""Invalidate requests and session-only context predating a personal-data reset."""
from alembic import op
import sqlalchemy as sa

revision = "0021_personal_data_version"
down_revision = "0020_brevo_delivery"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("data_version", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    with op.batch_alter_table("users") as batch:
        batch.drop_column("data_version")

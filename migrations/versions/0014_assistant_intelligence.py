"""Reviewed updates, AI evidence, and private search cache."""
from alembic import op
import sqlalchemy as sa

revision = "0014_assistant_intelligence"
down_revision = "0013_assistant"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("assistant_exchanges", sa.Column("meta_json", sa.Text(), nullable=False, server_default="{}"))
    with op.batch_alter_table("assistant_commitments") as batch:
        batch.add_column(sa.Column("details_json", sa.Text(), nullable=False, server_default="{}"))
        batch.add_column(sa.Column("target_commitment_id", sa.Integer(), nullable=True))
        batch.create_foreign_key("fk_commitment_update_target", "assistant_commitments",
                                 ["target_commitment_id"], ["id"], ondelete="SET NULL")
    op.create_table("assistant_embeddings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("vector_json", sa.Text(), nullable=False),
        sa.UniqueConstraint("owner_user_id", "fingerprint", "model", name="uq_assistant_embedding"))
    op.create_index("ix_assistant_embeddings_owner_user_id", "assistant_embeddings", ["owner_user_id"])


def downgrade():
    op.drop_table("assistant_embeddings")
    with op.batch_alter_table("assistant_commitments") as batch:
        batch.drop_constraint("fk_commitment_update_target", type_="foreignkey")
        batch.drop_column("target_commitment_id")
        batch.drop_column("details_json")
    op.drop_column("assistant_exchanges", "meta_json")

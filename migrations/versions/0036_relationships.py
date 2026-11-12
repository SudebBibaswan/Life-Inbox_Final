"""Add owner-scoped entity nodes, semantic relationships, and relationship lifecycle history."""

from alembic import op
import sqlalchemy as sa

revision = "0036_relationships"
down_revision = "0035_home_dashboard_indexes"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "entity_nodes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("normalized_name", sa.Text(), nullable=False),
        sa.Column("canonical_key", sa.Text(), nullable=True),
        sa.Column("topic_id", sa.Integer(), sa.ForeignKey("topics.id", ondelete="SET NULL"), nullable=True),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="SET NULL"), nullable=True),
        sa.Column("ambiguity_status", sa.Text(), nullable=False, server_default="resolved"),
        sa.Column("aliases_json", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_entity_nodes_owner", "entity_nodes", ["owner_user_id"])
    op.create_index("ix_entity_nodes_owner_type_name", "entity_nodes", ["owner_user_id", "entity_type", "normalized_name"])
    op.create_index(
        "uq_entity_nodes_owner_canonical",
        "entity_nodes",
        ["owner_user_id", "canonical_key"],
        unique=True,
        sqlite_where=sa.text("canonical_key IS NOT NULL"),
    )

    op.create_table(
        "semantic_relationships",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("relation_key", sa.Text(), nullable=False),
        sa.Column("relation_type", sa.Text(), nullable=False),
        sa.Column("source_entity_id", sa.Integer(), sa.ForeignKey("entity_nodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_entity_type", sa.Text(), nullable=False),
        sa.Column("source_label", sa.Text(), nullable=False),
        sa.Column("target_entity_id", sa.Integer(), sa.ForeignKey("entity_nodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("target_entity_type", sa.Text(), nullable=False),
        sa.Column("target_label", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=True),
        sa.Column("context_project_entity_id", sa.Integer(), sa.ForeignKey("entity_nodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_update_id", sa.Integer(), sa.ForeignKey("item_updates.id", ondelete="SET NULL"), nullable=True),
        sa.Column("target_item_id", sa.Integer(), sa.ForeignKey("inbox_items.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("target_task_id", sa.Integer(), sa.ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_version", sa.Text(), nullable=True),
        sa.Column("evidence_excerpt", sa.Text(), nullable=False, server_default=""),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.75"),
        sa.Column("basis", sa.Text(), nullable=False, server_default="explicit"),
        sa.Column("extraction_method", sa.Text(), nullable=False, server_default="rules"),
        sa.Column("provider", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="ACTIVE"),
        sa.Column("is_stale", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("user_corrected", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("user_confirmed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("dismissed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("superseded_by_id", sa.Integer(), nullable=True),
        sa.Column("resolved_by_item_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.Text(), nullable=False),
        sa.UniqueConstraint("owner_user_id", "relation_key", name="uq_sem_rel_owner_key"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_sem_rel_owner", "semantic_relationships", ["owner_user_id"])
    op.create_index("ix_sem_rel_owner_status", "semantic_relationships", ["owner_user_id", "status", "is_stale"])
    op.create_index("ix_sem_rel_owner_source_item", "semantic_relationships", ["owner_user_id", "source_item_id"])
    op.create_index("ix_sem_rel_owner_entities", "semantic_relationships", ["owner_user_id", "source_entity_id", "target_entity_id"])
    op.create_index("ix_sem_rel_owner_type", "semantic_relationships", ["owner_user_id", "relation_type"])

    op.create_table(
        "relationship_history",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("relationship_id", sa.Integer(), sa.ForeignKey("semantic_relationships.id", ondelete="CASCADE"), nullable=False),
        sa.Column("previous_status", sa.Text(), nullable=True),
        sa.Column("new_status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("triggered_by_item_id", sa.Integer(), nullable=True),
        sa.Column("triggered_by_update_id", sa.Integer(), nullable=True),
        sa.Column("evidence_excerpt", sa.Text(), nullable=True),
        sa.Column("created_at", sa.Text(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_rel_history_owner", "relationship_history", ["owner_user_id"])
    op.create_index("ix_rel_history_rel_created", "relationship_history", ["relationship_id", "created_at"])


def downgrade():
    op.drop_index("ix_rel_history_rel_created", table_name="relationship_history")
    op.drop_index("ix_rel_history_owner", table_name="relationship_history")
    op.drop_table("relationship_history")

    op.drop_index("ix_sem_rel_owner_type", table_name="semantic_relationships")
    op.drop_index("ix_sem_rel_owner_entities", table_name="semantic_relationships")
    op.drop_index("ix_sem_rel_owner_source_item", table_name="semantic_relationships")
    op.drop_index("ix_sem_rel_owner_status", table_name="semantic_relationships")
    op.drop_index("ix_sem_rel_owner", table_name="semantic_relationships")
    op.drop_table("semantic_relationships")

    op.drop_index("uq_entity_nodes_owner_canonical", table_name="entity_nodes")
    op.drop_index("ix_entity_nodes_owner_type_name", table_name="entity_nodes")
    op.drop_index("ix_entity_nodes_owner", table_name="entity_nodes")
    op.drop_table("entity_nodes")

"""Engineering upgrade: background jobs, idempotency records, AI telemetry, and versioning columns."""

from typing import Optional, Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0028_system_design_upgrades"
down_revision: Optional[str] = "0027_demo_workspace"
branch_labels: Optional[str] = None
depends_on: Optional[Union[str, Sequence[str]]] = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())

    # 1. Idempotency records table
    if "idempotency_records" not in tables:
        op.create_table(
            "idempotency_records",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
            sa.Column("idempotency_key", sa.Text(), nullable=False),
            sa.Column("request_path", sa.Text(), nullable=False),
            sa.Column("request_hash", sa.Text(), nullable=False),
            sa.Column("response_status", sa.Integer(), nullable=False),
            sa.Column("response_body", sa.Text(), nullable=False),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("expires_at", sa.Text(), nullable=True),
            sa.UniqueConstraint("owner_user_id", "idempotency_key", name="uq_idempotency_owner_key"),
            sqlite_autoincrement=True,
        )

    # 2. Background jobs table (durable relational job queue / outbox)
    if "background_jobs" not in tables:
        op.create_table(
            "background_jobs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True),
            sa.Column("job_type", sa.Text(), nullable=False, index=True),
            sa.Column("payload_json", sa.Text(), nullable=False),
            sa.Column("status", sa.Text(), nullable=False, server_default="pending", index=True),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("idempotency_key", sa.Text(), nullable=True),
            sa.Column("run_at", sa.Text(), nullable=False),
            sa.Column("locked_at", sa.Text(), nullable=True),
            sa.Column("locked_by", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("completed_at", sa.Text(), nullable=True),
            sqlite_autoincrement=True,
        )
        op.create_index("ix_background_jobs_status_run_at", "background_jobs", ["status", "run_at"])

    # 3. AI usage telemetry table
    if "ai_usage_telemetry" not in tables:
        op.create_table(
            "ai_usage_telemetry",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True),
            sa.Column("request_id", sa.Text(), nullable=True, index=True),
            sa.Column("operation", sa.Text(), nullable=False),
            sa.Column("provider", sa.Text(), nullable=False),
            sa.Column("model_name", sa.Text(), nullable=False),
            sa.Column("prompt_version", sa.Text(), nullable=True),
            sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("latency_ms", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("estimated_cost_usd", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("status", sa.Text(), nullable=False, server_default="success"),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sqlite_autoincrement=True,
        )

    # 4. Versioning columns on item_insights
    if "item_insights" in tables:
        columns = {c["name"] for c in sa.inspect(bind).get_columns("item_insights")}
        if "source_content_hash" not in columns:
            op.add_column("item_insights", sa.Column("source_content_hash", sa.Text(), nullable=True))
        if "prompt_version" not in columns:
            op.add_column("item_insights", sa.Column("prompt_version", sa.Text(), nullable=True))
        if "model_name" not in columns:
            op.add_column("item_insights", sa.Column("model_name", sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if "ai_usage_telemetry" in tables:
        op.drop_table("ai_usage_telemetry")
    if "background_jobs" in tables:
        op.drop_table("background_jobs")
    if "idempotency_records" in tables:
        op.drop_table("idempotency_records")

"""Add AI orchestration efficiency tables and telemetry/job columns.

Revision ID: 0038_ai_orchestration_efficiency
Revises: 0037_capture_intelligence
Create Date: 2026-11-11
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0038_ai_orchestration_efficiency"
down_revision: Union[str, Sequence[str], None] = "0037_capture_intelligence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_names(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _column_names(bind, table_name: str) -> set[str]:
    return {col["name"] for col in sa.inspect(bind).get_columns(table_name)}


def _index_names(bind, table_name: str) -> set[str]:
    return {idx["name"] for idx in sa.inspect(bind).get_indexes(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    tables = _table_names(bind)

    if "ai_usage_telemetry" in tables:
        cols = _column_names(bind, "ai_usage_telemetry")
        add_cols = [
            ("feature", sa.Text(), True, None),
            ("decision_route", sa.Text(), True, None),
            ("request_type", sa.Text(), True, None),
            ("cached_tokens", sa.Integer(), False, "0"),
            ("total_tokens", sa.Integer(), False, "0"),
            ("budget_allocated", sa.Integer(), True, None),
            ("budget_trimmed", sa.Integer(), False, "0"),
            ("token_source", sa.Text(), True, None),
            ("cache_hit", sa.Integer(), False, "0"),
            ("queue_wait_ms", sa.Float(), True, None),
            ("retry_count", sa.Integer(), False, "0"),
            ("error_code", sa.Text(), True, None),
            ("fallback_used", sa.Integer(), False, "0"),
        ]
        for col_name, col_type, nullable, default_val in add_cols:
            if col_name not in cols:
                op.add_column(
                    "ai_usage_telemetry",
                    sa.Column(col_name, col_type, nullable=nullable, server_default=default_val),
                )
        idxs = _index_names(bind, "ai_usage_telemetry")
        if "ix_ai_usage_telemetry_owner_created" not in idxs:
            op.create_index(
                "ix_ai_usage_telemetry_owner_created",
                "ai_usage_telemetry",
                ["owner_user_id", "created_at"],
            )
        if "ix_ai_usage_telemetry_feature" not in idxs:
            op.create_index(
                "ix_ai_usage_telemetry_feature",
                "ai_usage_telemetry",
                ["feature"],
            )

    if "background_jobs" in tables:
        cols = _column_names(bind, "background_jobs")
        if "priority" not in cols:
            op.add_column(
                "background_jobs",
                sa.Column("priority", sa.Integer(), nullable=False, server_default="50"),
            )
        if "batch_id" not in cols:
            op.add_column("background_jobs", sa.Column("batch_id", sa.Text(), nullable=True))
        if "queue_wait_ms" not in cols:
            op.add_column("background_jobs", sa.Column("queue_wait_ms", sa.Float(), nullable=True))
        idxs = _index_names(bind, "background_jobs")
        if "ix_background_jobs_priority_status_run_at" not in idxs:
            op.create_index(
                "ix_background_jobs_priority_status_run_at",
                "background_jobs",
                ["status", "priority", "run_at"],
            )
        if "ix_background_jobs_batch_id" not in idxs:
            op.create_index("ix_background_jobs_batch_id", "background_jobs", ["batch_id"])

    if "ai_cache" not in tables:
        op.create_table(
            "ai_cache",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "owner_user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("feature", sa.Text(), nullable=False),
            sa.Column("cache_key", sa.Text(), nullable=False),
            sa.Column("source_version", sa.Text(), nullable=True),
            sa.Column("model_name", sa.Text(), nullable=False),
            sa.Column("prompt_version", sa.Text(), nullable=False),
            sa.Column("request_type", sa.Text(), nullable=True),
            sa.Column("response_json", sa.Text(), nullable=False),
            sa.Column("hit_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("ttl_seconds", sa.Integer(), nullable=False, server_default="86400"),
            sa.Column("expires_at", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("last_hit_at", sa.Text(), nullable=True),
            sa.Column("invalidated_at", sa.Text(), nullable=True),
            sa.UniqueConstraint("owner_user_id", "feature", "cache_key", name="uq_ai_cache_owner_feature_key"),
        )
        op.create_index("ix_ai_cache_owner_user_id", "ai_cache", ["owner_user_id"])
        op.create_index(
            "ix_ai_cache_lookup",
            "ai_cache",
            ["owner_user_id", "feature", "cache_key", "invalidated_at"],
        )

    if "chat_summaries" not in tables:
        op.create_table(
            "chat_summaries",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "chat_id",
                sa.Integer(),
                sa.ForeignKey("chats.id", ondelete="CASCADE"),
                nullable=False,
                unique=True,
            ),
            sa.Column(
                "owner_user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("summarized_up_to_msg_id", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("summary_text", sa.Text(), nullable=False, server_default=""),
            sa.Column("structured_state_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("turn_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("source_version", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )
        op.create_index("ix_chat_summaries_owner_user_id", "chat_summaries", ["owner_user_id"])

    if "ai_quota_policies" not in tables:
        op.create_table(
            "ai_quota_policies",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column(
                "owner_user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=True,
                unique=True,
            ),
            sa.Column("daily_call_limit", sa.Integer(), nullable=True),
            sa.Column("daily_input_token_limit", sa.Integer(), nullable=True),
            sa.Column("daily_output_token_limit", sa.Integer(), nullable=True),
            sa.Column("monthly_token_limit", sa.Integer(), nullable=True),
            sa.Column("monthly_cost_limit_usd", sa.Float(), nullable=True),
            sa.Column("per_feature_limits_json", sa.Text(), nullable=True),
            sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
        )

    if "ai_batch_jobs" not in tables:
        op.create_table(
            "ai_batch_jobs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("batch_id", sa.Text(), nullable=False, unique=True),
            sa.Column(
                "owner_user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("batch_type", sa.Text(), nullable=False),
            sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
            sa.Column("priority", sa.Integer(), nullable=False, server_default="80"),
            sa.Column("total_items", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("processed_items", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("succeeded_items", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("skipped_items", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("failed_items", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cancel_requested", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("options_json", sa.Text(), nullable=True),
            sa.Column("cursor_json", sa.Text(), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
            sa.Column("completed_at", sa.Text(), nullable=True),
        )
        op.create_index("ix_ai_batch_jobs_owner_user_id", "ai_batch_jobs", ["owner_user_id"])
        op.create_index("ix_ai_batch_jobs_owner_status", "ai_batch_jobs", ["owner_user_id", "status"])


def downgrade() -> None:
    bind = op.get_bind()
    tables = _table_names(bind)

    for tbl in ("ai_batch_jobs", "ai_quota_policies", "chat_summaries", "ai_cache"):
        if tbl in tables:
            op.drop_table(tbl)

    if "background_jobs" in tables:
        cols = _column_names(bind, "background_jobs")
        idxs = _index_names(bind, "background_jobs")
        with op.batch_alter_table("background_jobs") as batch_op:
            if "ix_background_jobs_priority_status_run_at" in idxs:
                batch_op.drop_index("ix_background_jobs_priority_status_run_at")
            if "ix_background_jobs_batch_id" in idxs:
                batch_op.drop_index("ix_background_jobs_batch_id")
            for col_name in ("queue_wait_ms", "batch_id", "priority"):
                if col_name in cols:
                    batch_op.drop_column(col_name)

    if "ai_usage_telemetry" in tables:
        cols = _column_names(bind, "ai_usage_telemetry")
        idxs = _index_names(bind, "ai_usage_telemetry")
        with op.batch_alter_table("ai_usage_telemetry") as batch_op:
            if "ix_ai_usage_telemetry_owner_created" in idxs:
                batch_op.drop_index("ix_ai_usage_telemetry_owner_created")
            if "ix_ai_usage_telemetry_feature" in idxs:
                batch_op.drop_index("ix_ai_usage_telemetry_feature")
            for col_name in (
                "fallback_used",
                "error_code",
                "retry_count",
                "queue_wait_ms",
                "cache_hit",
                "token_source",
                "budget_trimmed",
                "budget_allocated",
                "total_tokens",
                "cached_tokens",
                "request_type",
                "decision_route",
                "feature",
            ):
                if col_name in cols:
                    batch_op.drop_column(col_name)

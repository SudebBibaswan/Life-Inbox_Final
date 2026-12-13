"""Isolated operational telemetry; no payloads or user foreign keys."""
from alembic import op
import sqlalchemy as sa

revision = "0032_engineering_console"
down_revision = "0031_intelligent_capture_updates"
branch_labels = depends_on = None


def upgrade():
    op.create_table("engineering_events",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("timestamp", sa.Float(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("component", sa.String(160), nullable=False),
        sa.Column("request_id", sa.String(32)), sa.Column("trace_id", sa.String(32)),
        sa.Column("span_id", sa.String(16)), sa.Column("parent_span_id", sa.String(16)),
        sa.Column("duration_ms", sa.Float()), sa.Column("status", sa.String(32)),
        sa.Column("route", sa.String(240)), sa.Column("method", sa.String(12)),
        sa.Column("status_code", sa.Integer()), sa.Column("details", sa.Text(), nullable=False))
    op.create_index("ix_engineering_time", "engineering_events", ["timestamp"])
    op.create_index("ix_engineering_kind_time", "engineering_events", ["kind", "timestamp"])
    op.create_index("ix_engineering_trace", "engineering_events", ["trace_id", "timestamp"])
    op.create_index("ix_engineering_route_time", "engineering_events", ["route", "timestamp"])


def downgrade():
    op.drop_table("engineering_events")

"""Indexes for the dashboard's metric and alert aggregates.

The dashboard's trend queries filter by metric_name and a time range; the
metrics primary key starts with timestamp, so it has to walk every interface
and process sample in the window to find the three metrics it wants. An alert
index serves the open-alert counts used by both the summary and the rail.
"""
from alembic import op
from sqlalchemy import text

revision = "c9d0e1f2a3b4"
down_revision = "b7f9c2d4e6a8"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "ix_metrics_name_time",
        "metrics",
        ["metric_name", text("timestamp DESC")],
        unique=False,
    )
    op.create_index(
        "ix_active_alerts_open_severity",
        "active_alerts",
        ["severity", text("triggered_at DESC")],
        unique=False,
        postgresql_where=text("resolved_at IS NULL"),
    )


def downgrade():
    op.drop_index("ix_active_alerts_open_severity", table_name="active_alerts")
    op.drop_index("ix_metrics_name_time", table_name="metrics")

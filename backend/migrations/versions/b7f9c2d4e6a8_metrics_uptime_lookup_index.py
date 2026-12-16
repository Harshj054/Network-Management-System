"""Add an index for the inventory's per-device uptime lookup.

The list used to scan the whole metrics table once for every device (ten
seconds for a thousand devices). The paged query only asks for one sample per
row, but it still needs an index that starts with device_id and metric_name.
"""
from alembic import op
from sqlalchemy import text

revision = "b7f9c2d4e6a8"
down_revision = "f6a7b8c9d0e1"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "ix_metrics_uptime_lookup",
        "metrics",
        ["device_id", "metric_name", text("timestamp DESC")],
        unique=False,
    )


def downgrade():
    op.drop_index("ix_metrics_uptime_lookup", table_name="metrics")

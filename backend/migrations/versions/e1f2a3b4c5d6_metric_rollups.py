"""Metric rollup tiers: 5-minute, 1-hour and 1-day summaries (RFP #23, #17).

Empty on creation. rollup_worker.py backfills them from the raw samples
that exist, then keeps them current.

Revision ID: e1f2a3b4c5d6
Revises: d1e2f3a4b5c6
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "e1f2a3b4c5d6"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None

TABLES = ("metric_rollups_5m", "metric_rollups_1h", "metric_rollups_1d")


def upgrade() -> None:
    for name in TABLES:
        op.create_table(
            name,
            sa.Column("bucket", sa.DateTime(timezone=True), nullable=False),
            sa.Column("device_id", sa.Integer(), nullable=False),
            sa.Column("metric_name", sa.String(100), nullable=False),
            sa.Column("label_hash", sa.String(16), nullable=False, server_default=""),
            sa.Column("labels", JSONB(), nullable=False, server_default="{}"),
            sa.Column("samples", sa.Integer(), nullable=False),
            sa.Column("avg", sa.Float(), nullable=False),
            sa.Column("min", sa.Float(), nullable=False),
            sa.Column("max", sa.Float(), nullable=False),
            sa.Column("last", sa.Float(), nullable=False),
            sa.Column("last_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("bucket", "device_id", "metric_name", "label_hash",
                                    name=f"{name}_pkey"),
        )
        # Charts: one series over a range.
        op.create_index(f"ix_{name}_series", name,
                        ["device_id", "metric_name", "label_hash", sa.text("bucket DESC")])
        # Group and estate aggregation: one metric across many devices.
        op.create_index(f"ix_{name}_name_bucket", name, ["metric_name", "bucket"])
    op.create_table(
        "metric_rollup_state",
        sa.Column("tier", sa.String(8), primary_key=True),
        sa.Column("done_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("metric_rollup_state")
    for name in TABLES:
        op.drop_table(name)

"""Record device state transitions and poller observation windows

Revision ID: e0f1a2b3c4d5
Revises: d9e0f1a2b3c4
Create Date: 2026-10-17

Until now nothing recorded *when* a device changed state. `devices.status`
holds the current value, `updated_at` moves on any field edit, and the
audit trail carries operator edits only -- the poller's status flips were
never written anywhere. So "how long has this been down" had no answer and
could not be reconstructed.

Two tables, because availability is a claim about two things:

  device_state_changes   one row per transition, never per poll. Logging
                         every poll would be 763 devices x 2,880 cycles a
                         day; transitions are a few thousand at worst.

  poller_runs            when the poller was actually watching. Without
                         this, our own restart reads as an estate-wide
                         outage and every availability figure is wrong in
                         a way nobody can see.

`devices.state_since` denormalises the current state's start so the
inventory list needs no join; the transition table is for history.
"""
from alembic import op
import sqlalchemy as sa

revision = "e0f1a2b3c4d5"
down_revision = "d9e0f1a2b3c4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("state_since", sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        "device_state_changes",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("device_id", sa.Integer,
                  sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        # NULL on the first observation of a device: there is no prior state,
        # which is different from a transition out of "unknown".
        sa.Column("previous_state", sa.String(10), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        # Stored rather than derived at read time. Deriving it needs the
        # neighbouring row, which turns every availability query into a
        # window function over the whole history of the device.
        sa.Column("previous_duration_seconds", sa.Float, nullable=True),
        sa.Column("source", sa.String(10), nullable=False, server_default="ping"),
    )
    op.create_index("ix_dsc_device_time", "device_state_changes",
                    ["device_id", "changed_at"])
    op.create_index("ix_dsc_time", "device_state_changes", ["changed_at"])

    op.create_table(
        "poller_runs",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("pid", sa.Integer, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        # Bumped once per cycle. The interval [started_at, last_seen_at] is
        # what the poller can honestly claim to have observed.
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cycles", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_index("ix_poller_runs_time", "poller_runs", ["started_at"])


def downgrade() -> None:
    op.drop_index("ix_poller_runs_time", table_name="poller_runs")
    op.drop_table("poller_runs")
    op.drop_index("ix_dsc_time", table_name="device_state_changes")
    op.drop_index("ix_dsc_device_time", table_name="device_state_changes")
    op.drop_table("device_state_changes")
    op.drop_column("devices", "state_since")

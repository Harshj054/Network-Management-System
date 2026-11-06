"""Add devices.attributes for vendor-reported facts

Revision ID: d9e0f1a2b3c4
Revises: c8d9e0f1a2b3
Create Date: 2026-10-17

A FortiGate reports a serial number, a firmware build, AV and IPS signature
versions, a VDOM count and an HA mode. None of those fit the fixed columns,
and giving each its own column would add a column that is blank on every
device that is not a FortiGate — the next vendor would add five more.

JSONB instead: sparse by nature, so a device carries exactly the facts its
agent actually reported and nothing else. The poller owns the contents; the
keys are whatever the vendor module decided to name them.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "d9e0f1a2b3c4"
down_revision = "c8d9e0f1a2b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "devices",
        sa.Column(
            "attributes",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("devices", "attributes")

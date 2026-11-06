"""Add reports.params

A report over the device estate has to record what it was a report *of*.
An estate export is filtered -- "72 of 1017 devices, vendor untagged, with
open alerts" -- and a device export names one device. Without that stored
alongside the row, a document retrieved a year later states a count with no
way to tell which subset produced it, and regenerating it is guesswork.

JSONB rather than columns per filter: the filter set belongs to the device
roster and will change with it, and widening the reports table every time a
filter is added would couple two things that have no reason to move
together.

Revision ID: b7c8d9e0f1a2
Revises: a6b7c8d9e0f1
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b7c8d9e0f1a2"
down_revision = "a6b7c8d9e0f1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "reports",
        sa.Column("params", postgresql.JSONB(astext_type=sa.Text()),
                  server_default="{}", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("reports", "params")

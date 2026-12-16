"""Devices can be marked as critical infrastructure, or hidden from Inventory.

Both are a person's judgement about the device, never set by the poller.
Hidden only takes a device out of the Inventory lists (it has a tab of its
own); it is still polled and still raises alerts.

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
"""
import sqlalchemy as sa
from alembic import op

revision = "f6a7b8c9d0e1"
down_revision = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("is_critical", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("devices", sa.Column("is_hidden", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("devices", "is_hidden")
    op.drop_column("devices", "is_critical")

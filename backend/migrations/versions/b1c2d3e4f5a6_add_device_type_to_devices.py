"""add device_type to devices

Revision ID: b1c2d3e4f5a6
Revises: 34e0d093f2a5
Create Date: 2026-09-24 00:00:00.000000

Split from the designed-topology tables so the column can roll back
independently of the canvas.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'b1c2d3e4f5a6'
down_revision: Union[str, Sequence[str], None] = '34e0d093f2a5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Nullable with no server_default: NULL means "untagged", which is
    # deliberately distinct from the explicit "other" role.
    op.add_column('devices', sa.Column('device_type', sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column('devices', 'device_type')

"""unique active alert per device rule when open

Revision ID: 34e0d093f2a5
Revises: a1b2c3d4e5f6
Create Date: 2026-07-09 12:04:36.710562

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '34e0d093f2a5'
down_revision: Union[str, Sequence[str], None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index(
        "ix_active_alerts_unique_open",
        "active_alerts",
        ["device_id", "alert_rule_id"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_active_alerts_unique_open", table_name="active_alerts")

"""Drop config_metadata — the configuration backup feature was removed.

The feature it supported (SSH config capture, diff and restore) is gone
along with its route, worker, schema and the CFG-01..04 compliance checks.
The table is dropped rather than left dormant because a table nothing reads
is a table nobody maintains, and a later reader would reasonably assume the
rows still mean something.

Nothing is done to the audit trail. Historical config.* events stay exactly
where they are: deleting them would break the hash chain, and they remain a
truthful record of what was done while the feature existed.

The downgrade recreates the table but cannot recreate its rows. Captured
.cfg files are left in backend/storage/configs/ and are not touched here.

Revision ID: f1a2b3c4d5e6
Revises: e0f1a2b3c4d5
"""
from alembic import op
import sqlalchemy as sa

revision = "f1a2b3c4d5e6"
down_revision = "e0f1a2b3c4d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("config_metadata")


def downgrade() -> None:
    op.create_table(
        "config_metadata",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("file_path", sa.String(length=500), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("backup_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_config_metadata_id", "config_metadata", ["id"])

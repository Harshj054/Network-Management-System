"""Stop cascading device deletes into metrics.

Deleting a device used to delete its whole metric history in the same
transaction through ON DELETE CASCADE, which made deleting a few hundred
devices take minutes. Without the foreign key the device row goes at once and
app.core.metric_purge removes the history afterwards in small batches.
The (device_id, timestamp) index stays: reads and the purge both use it.

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
"""
from alembic import op

revision = "e5f6a7b8c9d0"
down_revision = "d4e5f6a7b8c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE metrics DROP CONSTRAINT IF EXISTS metrics_device_id_fkey")


def downgrade() -> None:
    # Samples of devices deleted since the upgrade would violate the key.
    op.execute("DELETE FROM metrics m WHERE NOT EXISTS (SELECT 1 FROM devices d WHERE d.id = m.device_id)")
    op.execute(
        "ALTER TABLE metrics ADD CONSTRAINT metrics_device_id_fkey "
        "FOREIGN KEY (device_id) REFERENCES devices(id) ON DELETE CASCADE"
    )

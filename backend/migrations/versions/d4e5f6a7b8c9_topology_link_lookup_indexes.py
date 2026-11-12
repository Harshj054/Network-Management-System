"""Indexes for looking up topology links by endpoint and type.

Existing databases already have these: they were created by hand and never
written as a migration, so a fresh install lacked them. IF NOT EXISTS keeps
this a no-op where they are present.

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
"""
from alembic import op

revision = "d4e5f6a7b8c9"
down_revision = "c3d4e5f6a7b8"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_topology_links_src", "source_device_id"),
    ("ix_topology_links_tgt", "target_device_id"),
    ("ix_topology_links_type", "link_type"),
)


def upgrade() -> None:
    for name, column in INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON topology_links ({column})")


def downgrade() -> None:
    for name, _ in INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")

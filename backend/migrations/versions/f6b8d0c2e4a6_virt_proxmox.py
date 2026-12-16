"""Proxmox VE as a virtualisation platform

Only the platform check constraint changes: Proxmox uses the existing
connection, cluster, host and VM tables, and its guest type (VM or
container) lives in `virt_vms.detail`. The login back-off counter lives in
`virt_connections.counts`, so no column is added.

Revision ID: f6b8d0c2e4a6
Revises: e5a7c9b1d3f5
"""
import sqlalchemy as sa
from alembic import op

revision = "f6b8d0c2e4a6"
down_revision = "e5a7c9b1d3f5"
branch_labels = None
depends_on = None

OLD = ("vmware", "nutanix", "xen", "kvm")
NEW = OLD + ("proxmox",)


def _check(platforms) -> str:
    return "platform in (" + ",".join(f"'{p}'" for p in platforms) + ")"


def upgrade() -> None:
    op.drop_constraint("ck_virt_platform", "virt_connections", type_="check")
    op.create_check_constraint("ck_virt_platform", "virt_connections", _check(NEW))


def downgrade() -> None:
    # Refuse rather than silently delete monitored estates: remove Proxmox
    # connections in the UI first (their clusters, hosts and VMs cascade).
    n = op.get_bind().execute(sa.text(
        "select count(*) from virt_connections where platform = 'proxmox'")).scalar()
    if n:
        raise RuntimeError(f"{n} Proxmox connection(s) exist; delete them before downgrading")
    op.drop_constraint("ck_virt_platform", "virt_connections", type_="check")
    op.create_check_constraint("ck_virt_platform", "virt_connections", _check(OLD))

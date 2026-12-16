"""Microsoft Hyper-V as a virtualisation platform

Hyper-V uses the existing connection, cluster, host and VM tables. Two
changes only:

* the platform check constraint accepts 'hyperv';
* `virt_connections.options` (JSONB, default {}) holds per-platform
  connection options, validated by the API; today only Hyper-V's optional
  JEA endpoint name. Existing rows get {} and are otherwise untouched.

Revision ID: a8c0e2f4b6d8
Revises: f6b8d0c2e4a6
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a8c0e2f4b6d8"
down_revision = "f6b8d0c2e4a6"
branch_labels = None
depends_on = None

OLD = ("vmware", "nutanix", "xen", "kvm", "proxmox")
NEW = OLD + ("hyperv",)


def _check(platforms) -> str:
    return "platform in (" + ",".join(f"'{p}'" for p in platforms) + ")"


def upgrade() -> None:
    op.add_column("virt_connections",
                  sa.Column("options", JSONB(), nullable=False, server_default="{}"))
    op.drop_constraint("ck_virt_platform", "virt_connections", type_="check")
    op.create_check_constraint("ck_virt_platform", "virt_connections", _check(NEW))


def downgrade() -> None:
    # Refuse rather than silently delete monitored estates: remove Hyper-V
    # connections in the UI first (their clusters, hosts and VMs cascade).
    n = op.get_bind().execute(sa.text(
        "select count(*) from virt_connections where platform = 'hyperv'")).scalar()
    if n:
        raise RuntimeError(f"{n} Hyper-V connection(s) exist; delete them before downgrading")
    op.drop_constraint("ck_virt_platform", "virt_connections", type_="check")
    op.create_check_constraint("ck_virt_platform", "virt_connections", _check(OLD))
    op.drop_column("virt_connections", "options")

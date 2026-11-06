"""Groups defined by entries, and grants with a level, branch and expiry.

A group used to be one subnet. It now holds any mix of subnets, ranges, single
addresses and specific devices, plus exclusions. Each existing group's subnet
becomes its first entry, so its membership does not change.

An existing grant keeps what it allowed: operators can change their devices,
read-only accounts cannot. No grant gains a branch limit or an expiry.

The downgrade restores one subnet per group, so a group using ranges or
exclusions loses them. It takes the group's first subnet entry, or a harmless
single address if it has none.

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
"""
import sqlalchemy as sa
from alembic import op

revision = "c3d4e5f6a7b8"
down_revision = "b2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "subnet_group_entries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("group_id", sa.Integer(),
                  sa.ForeignKey("subnet_groups.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("value", sa.String(100), nullable=True),
        sa.Column("device_id", sa.Integer(),
                  sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=True),
        sa.Column("exclude", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_subnet_group_entries_group", "subnet_group_entries", ["group_id"])
    op.execute("""
        INSERT INTO subnet_group_entries (group_id, kind, value, exclude)
        SELECT id, 'subnet', cidr, false FROM subnet_groups
    """)
    op.drop_column("subnet_groups", "cidr")

    op.add_column("subnet_group_users", sa.Column(
        "access_level", sa.String(10), nullable=False, server_default="view"))
    op.add_column("subnet_group_users", sa.Column(
        "branch_id", sa.Integer(),
        sa.ForeignKey("subnet_branches.id", ondelete="CASCADE"), nullable=True))
    op.add_column("subnet_group_users", sa.Column(
        "expires_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("""
        UPDATE subnet_group_users g SET access_level = 'operate'
        FROM users u WHERE u.id = g.user_id AND u.role = 'operator'
    """)


def downgrade() -> None:
    op.drop_column("subnet_group_users", "expires_at")
    op.drop_column("subnet_group_users", "branch_id")
    op.drop_column("subnet_group_users", "access_level")
    op.add_column("subnet_groups", sa.Column("cidr", sa.String(43), nullable=True))
    op.execute("""
        UPDATE subnet_groups g SET cidr = COALESCE(
          (SELECT e.value FROM subnet_group_entries e
            WHERE e.group_id = g.id AND e.kind = 'subnet' AND NOT e.exclude
            ORDER BY e.id LIMIT 1),
          '0.0.0.0/32')
    """)
    op.alter_column("subnet_groups", "cidr", nullable=False)
    op.drop_table("subnet_group_entries")

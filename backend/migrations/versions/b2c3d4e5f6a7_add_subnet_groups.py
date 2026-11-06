"""Subnet groups, branches, device display names and first-login passwords.

Hand-written, like the others here, because autogenerate against this database
proposes dropping every table it does not find in Base.metadata. That database
is shared with another product, which owns `access_groups` and `asset_groups`.
Those names are why these tables are all prefixed `subnet_`.

The two new `users` columns carry server defaults on purpose: the other product
inserts into this table too, and knows nothing about them.

`device_scope` defaults to 'all' so this migration changes nobody's access.
An account becomes restricted when an administrator places it in a group.

Revision ID: b2c3d4e5f6a7
Revises: f1a2b3c4d5e6
"""
import sqlalchemy as sa
from alembic import op

revision = "b2c3d4e5f6a7"
down_revision = "f1a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("display_name", sa.String(255), nullable=True))
    op.add_column("users", sa.Column(
        "must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("users", sa.Column(
        "device_scope", sa.String(10), nullable=False, server_default="all"))

    op.create_table(
        "subnet_groups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("cidr", sa.String(43), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("default_password_hash", sa.String(255), nullable=False),
        sa.Column("created_by", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "subnet_branches",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("group_id", sa.Integer(),
                  sa.ForeignKey("subnet_groups.id", ondelete="CASCADE"), nullable=False),
        sa.Column("parent_id", sa.Integer(),
                  sa.ForeignKey("subnet_branches.id", ondelete="CASCADE"), nullable=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_subnet_branches_group", "subnet_branches", ["group_id"])
    op.create_index("ix_subnet_branches_parent", "subnet_branches", ["parent_id"])
    op.create_table(
        "subnet_branch_devices",
        sa.Column("group_id", sa.Integer(),
                  sa.ForeignKey("subnet_groups.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("device_id", sa.Integer(),
                  sa.ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("branch_id", sa.Integer(),
                  sa.ForeignKey("subnet_branches.id", ondelete="CASCADE"), nullable=False),
    )
    op.create_index("ix_subnet_branch_devices_branch", "subnet_branch_devices", ["branch_id"])
    op.create_table(
        "subnet_group_users",
        sa.Column("group_id", sa.Integer(),
                  sa.ForeignKey("subnet_groups.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("granted_at", sa.DateTime(timezone=True),
                  nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_subnet_group_users_user", "subnet_group_users", ["user_id"])


def downgrade() -> None:
    op.drop_table("subnet_group_users")
    op.drop_table("subnet_branch_devices")
    op.drop_table("subnet_branches")
    op.drop_table("subnet_groups")
    op.drop_column("users", "device_scope")
    op.drop_column("users", "must_change_password")
    op.drop_column("devices", "display_name")

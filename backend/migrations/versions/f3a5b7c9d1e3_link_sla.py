"""Primary/secondary link SLA (Task 3.3, RFP #21): interface state history
and link groups.

The interface history starts empty; `python -m app.sla.interface_state
--backfill` fills it from the raw if_oper_status samples still held.

Revision ID: f3a5b7c9d1e3
Revises: e2f4a6b8c0d2
"""
import sqlalchemy as sa
from alembic import op

revision = "f3a5b7c9d1e3"
down_revision = "e2f4a6b8c0d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "interface_state_changes",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("interface", sa.String(255), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("oper_status", sa.SmallInteger(), nullable=True),
        sa.Column("previous_state", sa.String(20), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_iface_state_series", "interface_state_changes",
                    ["device_id", "interface", "changed_at"])
    op.create_table(
        "link_groups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("site", sa.String(120), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("period", sa.String(10), nullable=False, server_default="month"),
        sa.Column("combined_target_pct", sa.Float(), nullable=True),
        sa.Column("alarm_all_down", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("down_severity", sa.String(10), nullable=False, server_default="critical"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint("combined_target_pct IS NULL OR "
                           "(combined_target_pct > 0 AND combined_target_pct <= 100)",
                           name="ck_link_group_target"),
        sa.CheckConstraint("period IN ('week','month','quarter')", name="ck_link_group_period"),
        sa.CheckConstraint("down_severity IN ('critical','major','minor','warning')",
                           name="ck_link_group_severity"),
    )
    op.create_table(
        "link_group_members",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("link_group_id", sa.Integer(),
                  sa.ForeignKey("link_groups.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("interface", sa.String(255), nullable=False),
        sa.Column("role", sa.String(10), nullable=False, server_default="primary"),
        sa.Column("position", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("isp_name", sa.String(120), nullable=True),
        sa.Column("circuit_id", sa.String(120), nullable=True),
        sa.Column("target_pct", sa.Float(), nullable=True),
        sa.CheckConstraint("role IN ('primary','secondary','backup')", name="ck_link_member_role"),
        sa.CheckConstraint("target_pct IS NULL OR (target_pct > 0 AND target_pct <= 100)",
                           name="ck_link_member_target"),
        sa.UniqueConstraint("link_group_id", "device_id", "interface", name="uq_link_member"),
    )


def downgrade() -> None:
    op.execute("UPDATE active_alerts SET resolved_at = now(), state = 'cleared', "
               "cleared_reason = 'expired' WHERE resolved_at IS NULL AND source = 'link'")
    op.drop_table("link_group_members")
    op.drop_table("link_groups")
    op.drop_index("ix_iface_state_series", table_name="interface_state_changes")
    op.drop_table("interface_state_changes")

"""SLA targets and status (Task 3.2, RFP #6).

Revision ID: e2f4a6b8c0d2
Revises: d1e3f5a7b9c1
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "e2f4a6b8c0d2"
down_revision = "d1e3f5a7b9c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sla_definitions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("scope_type", sa.String(10), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("period", sa.String(10), nullable=False, server_default="month"),
        sa.Column("calendar", sa.String(10), nullable=False, server_default="24x7"),
        sa.Column("business_days", ARRAY(sa.SmallInteger()), nullable=False,
                  server_default="{0,1,2,3,4}"),
        sa.Column("business_start", sa.Time(), nullable=False, server_default="09:00"),
        sa.Column("business_end", sa.Time(), nullable=False, server_default="18:00"),
        sa.Column("availability_target_pct", sa.Float(), nullable=True),
        sa.Column("warning_budget_pct", sa.Integer(), nullable=False, server_default="80"),
        sa.Column("alarms_enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("breach_severity", sa.String(10), nullable=False, server_default="major"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint("scope_type IN ('all','critical','group','branch','device')",
                           name="ck_sla_scope"),
        sa.CheckConstraint("(scope_type IN ('all','critical')) = (scope_id IS NULL)",
                           name="ck_sla_scope_id"),
        sa.CheckConstraint("period IN ('week','month','quarter')", name="ck_sla_period"),
        sa.CheckConstraint("calendar IN ('24x7','business')", name="ck_sla_calendar"),
        sa.CheckConstraint("availability_target_pct IS NULL OR "
                           "(availability_target_pct > 0 AND availability_target_pct <= 100)",
                           name="ck_sla_target"),
        sa.CheckConstraint("warning_budget_pct BETWEEN 1 AND 100", name="ck_sla_warning"),
        sa.CheckConstraint("business_end > business_start", name="ck_sla_hours"),
        sa.CheckConstraint("breach_severity IN ('critical','major','minor','warning')",
                           name="ck_sla_breach_severity"),
    )
    op.create_table(
        "sla_performance_targets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sla_id", sa.Integer(), sa.ForeignKey("sla_definitions.id", ondelete="CASCADE"),
                  nullable=False, index=True),
        sa.Column("metric_name", sa.String(100), nullable=False),
        sa.Column("comparator", sa.String(2), nullable=False, server_default="<="),
        sa.Column("target_value", sa.Float(), nullable=False),
        sa.Column("required_pct", sa.Float(), nullable=False, server_default="95"),
        sa.CheckConstraint("comparator IN ('<=','>=')", name="ck_sla_perf_comparator"),
        sa.CheckConstraint("required_pct > 0 AND required_pct <= 100", name="ck_sla_perf_required"),
        sa.UniqueConstraint("sla_id", "metric_name", name="uq_sla_perf_metric"),
    )
    op.create_table(
        "sla_status",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("sla_id", sa.Integer(), sa.ForeignKey("sla_definitions.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("device_id", sa.Integer(), sa.ForeignKey("devices.id", ondelete="CASCADE"),
                  nullable=True),
        sa.Column("target", sa.String(100), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("target_pct", sa.Float(), nullable=False),
        sa.Column("compliance_pct", sa.Float(), nullable=True),
        sa.Column("measured_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("bad_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("excluded_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("budget_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("budget_remaining_seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("budget_used_pct", sa.Float(), nullable=True),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("detail", JSONB(), nullable=True),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint("state IN ('ok','warning','breached','no_data')",
                           name="ck_sla_status_state"),
    )
    op.create_index("uq_sla_status_key", "sla_status",
                    ["sla_id", sa.text("coalesce(device_id, 0)"), "target", "period_start"],
                    unique=True)
    op.create_index("ix_sla_status_device", "sla_status", ["device_id", "period_start"])


def downgrade() -> None:
    op.execute("UPDATE active_alerts SET resolved_at = now(), state = 'cleared', "
               "cleared_reason = 'expired' WHERE resolved_at IS NULL AND source = 'sla'")
    op.drop_table("sla_status")
    op.drop_table("sla_performance_targets")
    op.drop_table("sla_definitions")

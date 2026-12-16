"""Maintenance windows (Task 3.1, RFP #20): windows and their materialised
occurrences.

Revision ID: d1e3f5a7b9c1
Revises: c5e7a9b1d3f5
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "d1e3f5a7b9c1"
down_revision = "c5e7a9b1d3f5"
branch_labels = None
depends_on = None


def _effects():
    return [sa.Column("suppress_polling", sa.Boolean(), nullable=False, server_default="true"),
            sa.Column("suppress_alarms", sa.Boolean(), nullable=False, server_default="true"),
            sa.Column("pause_sla", sa.Boolean(), nullable=False, server_default="true")]


def upgrade() -> None:
    op.create_table(
        "maintenance_windows",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("scope_type", sa.String(10), nullable=False),
        sa.Column("scope_ids", ARRAY(sa.Integer()), nullable=True),
        sa.Column("components", ARRAY(sa.String(20)), nullable=True),
        *_effects(),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_minutes", sa.Integer(), nullable=False),
        sa.Column("recurrence", sa.String(10), nullable=False, server_default="none"),
        sa.Column("interval", sa.SmallInteger(), nullable=False, server_default="1"),
        sa.Column("weekdays", ARRAY(sa.SmallInteger()), nullable=True),
        sa.Column("month_day", sa.SmallInteger(), nullable=True),
        sa.Column("until_date", sa.Date(), nullable=True),
        sa.Column("occurrence_count", sa.Integer(), nullable=True),
        sa.Column("timezone", sa.String(40), nullable=False, server_default="Asia/Kolkata"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint("scope_type IN ('device','group','branch','all')", name="ck_maint_scope"),
        sa.CheckConstraint("(scope_type = 'all') = (scope_ids IS NULL)", name="ck_maint_scope_ids"),
        sa.CheckConstraint("recurrence IN ('none','daily','weekly','monthly')",
                           name="ck_maint_recurrence"),
        sa.CheckConstraint("duration_minutes BETWEEN 1 AND 10080", name="ck_maint_duration"),
        sa.CheckConstraint("interval >= 1 AND interval <= 52", name="ck_maint_interval"),
        sa.CheckConstraint("suppress_polling OR suppress_alarms OR pause_sla",
                           name="ck_maint_does_something"),
    )
    op.create_table(
        "maintenance_occurrences",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("window_id", sa.Integer(),
                  sa.ForeignKey("maintenance_windows.id", ondelete="SET NULL"), nullable=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("scope_type", sa.String(10), nullable=False),
        sa.Column("scope_ids", ARRAY(sa.Integer()), nullable=True),
        sa.Column("components", ARRAY(sa.String(20)), nullable=True),
        sa.Column("suppress_polling", sa.Boolean(), nullable=False),
        sa.Column("suppress_alarms", sa.Boolean(), nullable=False),
        sa.Column("pause_sla", sa.Boolean(), nullable=False),
        sa.Column("ended_early_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint("ends_at > starts_at", name="ck_maint_occ_span"),
    )
    op.create_index("ix_maint_occ_span", "maintenance_occurrences", ["starts_at", "ends_at"])
    op.create_index("ix_maint_occ_window", "maintenance_occurrences", ["window_id", "starts_at"])


def downgrade() -> None:
    # Alarms a window was hiding go back to the active list.
    op.execute("UPDATE active_alerts SET state = 'active', suppressed_by = NULL "
               "WHERE resolved_at IS NULL AND suppressed_by LIKE 'window%'")
    op.drop_table("maintenance_occurrences")
    op.drop_table("maintenance_windows")

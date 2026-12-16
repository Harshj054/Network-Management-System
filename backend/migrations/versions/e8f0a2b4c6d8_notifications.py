"""Notification dispatch (Task 5.1, RFP #14, #22 without email/SMS, #11):
channels, policies, the delivery log, pop-up inbox and audio preferences.

Revision ID: e8f0a2b4c6d8
Revises: d7e9f1a3b5c7
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e8f0a2b4c6d8"
down_revision = "d7e9f1a3b5c7"
branch_labels = None
depends_on = None

TZ = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "notification_channels",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("description", sa.Text()),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("config", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("secret_encrypted", sa.Text()),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("updated_at", TZ, nullable=False),
        sa.CheckConstraint("kind IN ('popup','audio','script','snmp_trap','webhook','email','sms')",
                           name="ck_notification_channel_kind"),
    )
    op.create_table(
        "notification_policies",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False, unique=True),
        sa.Column("description", sa.Text()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("stop_on_match", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("scope_type", sa.String(10), nullable=False, server_default="all"),
        sa.Column("scope_id", sa.Integer()),
        sa.Column("severities", postgresql.ARRAY(sa.String(10))),
        sa.Column("sources", postgresql.ARRAY(sa.String(20))),
        sa.Column("categories", postgresql.ARRAY(sa.String(16))),
        sa.Column("on_events", postgresql.ARRAY(sa.String(16)), nullable=False,
                  server_default="{raised}"),
        sa.Column("schedule", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("user_ids", postgresql.ARRAY(sa.Integer()), nullable=False, server_default="{}"),
        sa.Column("team_ids", postgresql.ARRAY(sa.Integer()), nullable=False, server_default="{}"),
        sa.Column("notify_assignee", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("steps", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("throttle_minutes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_per_hour", sa.Integer()),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("updated_at", TZ, nullable=False),
        sa.CheckConstraint("scope_type IN ('all','critical','group','branch','device')",
                           name="ck_notification_policy_scope"),
        sa.CheckConstraint("throttle_minutes >= 0", name="ck_notification_policy_throttle"),
    )
    op.create_table(
        "notification_log",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("at", TZ, nullable=False),
        sa.Column("policy_id", sa.Integer(),
                  sa.ForeignKey("notification_policies.id", ondelete="SET NULL")),
        sa.Column("channel_id", sa.Integer(),
                  sa.ForeignKey("notification_channels.id", ondelete="SET NULL")),
        sa.Column("alert_id", sa.Integer(), sa.ForeignKey("active_alerts.id", ondelete="SET NULL")),
        sa.Column("device_id", sa.Integer()),
        sa.Column("event", sa.String(16), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("ref", sa.String(40), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_try_at", TZ),
        sa.Column("recipients", postgresql.ARRAY(sa.Integer()), nullable=False),
        sa.Column("detail", postgresql.JSONB(), nullable=False),
        sa.Column("error", sa.Text()),
    )
    op.create_index("uq_notification_log_claim", "notification_log",
                    ["policy_id", "channel_id", "alert_id", "event", "step", "ref"], unique=True)
    op.create_index("ix_notification_log_at", "notification_log", ["at"])
    op.create_index("ix_notification_log_throttle", "notification_log",
                    ["policy_id", "device_id", "at"])
    op.create_index("ix_notification_log_retry", "notification_log", ["status", "next_try_at"])
    op.create_table(
        "notification_inbox",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("log_id", sa.BigInteger(),
                  sa.ForeignKey("notification_log.id", ondelete="SET NULL")),
        sa.Column("alert_id", sa.Integer(), sa.ForeignKey("active_alerts.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(6), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("sound", sa.String(20)),
        sa.Column("created_at", TZ, nullable=False),
        sa.Column("acknowledged_at", TZ),
        sa.CheckConstraint("kind IN ('popup','audio')", name="ck_notification_inbox_kind"),
    )
    op.create_index("ix_notification_inbox_user_open", "notification_inbox",
                    ["user_id", "acknowledged_at"])
    op.create_table(
        "notification_preferences",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("muted", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("audio", postgresql.JSONB(), nullable=False, server_default="{}"),
        sa.Column("updated_at", TZ, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("notification_preferences")
    op.drop_table("notification_inbox")
    op.drop_table("notification_log")
    op.drop_table("notification_policies")
    op.drop_table("notification_channels")

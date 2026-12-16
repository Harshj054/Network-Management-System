"""Alarm pipeline (Task 2.1, RFP #10, #13): alarm state, counts,
acknowledgement, correlation, suppression rules, settings, device parents.

Duplicate open alarms (two open rows for one problem, left by the old
code) are collapsed before the unique index on the de-duplication key is
built: the newest stays open, the rest are cleared as "expired".

Revision ID: c5e7a9b1d3f5
Revises: b4d6f8a0c2e4
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "c5e7a9b1d3f5"
down_revision = "b4d6f8a0c2e4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    add = lambda col: op.add_column("active_alerts", col)  # noqa: E731
    add(sa.Column("state", sa.String(12), nullable=False, server_default="active"))
    add(sa.Column("count", sa.Integer(), nullable=False, server_default="1"))
    add(sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True))
    add(sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))
    add(sa.Column("parent_alert_id", sa.Integer(),
                  sa.ForeignKey("active_alerts.id", ondelete="SET NULL",
                                name="fk_active_alerts_parent_alert_id"), nullable=True))
    add(sa.Column("suppressed_by", sa.String(60), nullable=True))
    add(sa.Column("cleared_reason", sa.String(20), nullable=True))
    add(sa.Column("clear_message", sa.Text(), nullable=True))
    add(sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True))
    add(sa.Column("acknowledged_by", sa.Integer(),
                  sa.ForeignKey("users.id", ondelete="SET NULL",
                                name="fk_active_alerts_acknowledged_by"), nullable=True))
    # The estate-wide flood summary belongs to no device.
    op.alter_column("active_alerts", "device_id", nullable=True)

    op.execute("UPDATE active_alerts SET state = 'cleared' WHERE resolved_at IS NOT NULL")
    op.execute("UPDATE active_alerts SET first_seen_at = triggered_at")
    op.execute("UPDATE active_alerts SET last_seen_at = triggered_at")
    op.execute("""
        WITH ranked AS (
            SELECT id, row_number() OVER (PARTITION BY dedup_key
                                          ORDER BY triggered_at DESC, id DESC) AS n
            FROM active_alerts WHERE resolved_at IS NULL AND dedup_key IS NOT NULL
        )
        UPDATE active_alerts a SET resolved_at = now(), state = 'cleared', cleared_reason = 'expired'
        FROM ranked WHERE ranked.id = a.id AND ranked.n > 1
    """)
    op.create_check_constraint("ck_active_alerts_state", "active_alerts",
                               "state IN ('active','suppressed','cleared')")
    op.create_check_constraint(
        "ck_active_alerts_cleared_reason", "active_alerts",
        "cleared_reason IS NULL OR cleared_reason IN ('condition','manual','parent_cleared','expired')")
    op.drop_index("ix_active_alerts_unique_open", table_name="active_alerts")
    op.create_index("ix_active_alerts_open_dedup", "active_alerts", ["dedup_key"], unique=True,
                    postgresql_where=sa.text("resolved_at IS NULL"))
    op.execute("CREATE INDEX ix_active_alerts_state_triggered ON active_alerts "
               "(state, triggered_at DESC)")
    op.create_index("ix_active_alerts_parent_alert_id", "active_alerts", ["parent_alert_id"])

    op.create_table(
        "suppression_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("scope_type", sa.String(10), nullable=False, server_default="all"),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("severities", ARRAY(sa.String(10)), nullable=True),
        sa.Column("sources", ARRAY(sa.String(20)), nullable=True),
        sa.Column("metric_names", ARRAY(sa.String(100)), nullable=True),
        sa.Column("message_regex", sa.Text(), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("action", sa.String(10), nullable=False, server_default="suppress"),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("scope_type IN ('all','group','branch','device')",
                           name="ck_suppression_rule_scope"),
        sa.CheckConstraint("action IN ('suppress','drop')", name="ck_suppression_rule_action"),
        sa.CheckConstraint("(scope_type = 'all') = (scope_id IS NULL)",
                           name="ck_suppression_rule_scope_id"),
        sa.CheckConstraint("char_length(message_regex) <= 200",
                           name="ck_suppression_rule_regex_len"),
    )
    op.create_table(
        "alarm_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("hold_raise_seconds_default", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hold_clear_seconds_default", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("hold_overrides", JSONB(), nullable=False, server_default="{}"),
        sa.Column("flood_device_limit", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("flood_device_window_s", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("flood_global_limit", sa.Integer(), nullable=False, server_default="200"),
        sa.Column("flood_global_window_s", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("flood_quiet_s", sa.Integer(), nullable=False, server_default="120"),
        sa.Column("correlation_enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("correlation_grace_s", sa.Integer(), nullable=False, server_default="120"),
        sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("id = 1", name="ck_alarm_settings_single_row"),
    )
    op.execute("INSERT INTO alarm_settings (id) VALUES (1)")

    op.add_column("devices", sa.Column(
        "parent_device_id", sa.Integer(),
        sa.ForeignKey("devices.id", ondelete="SET NULL", name="fk_devices_parent_device_id"),
        nullable=True))
    op.create_index("ix_devices_parent_device_id", "devices", ["parent_device_id"])
    op.create_check_constraint("ck_devices_parent_not_self", "devices",
                               "parent_device_id IS NULL OR parent_device_id <> id")


def downgrade() -> None:
    op.drop_constraint("ck_devices_parent_not_self", "devices", type_="check")
    op.drop_index("ix_devices_parent_device_id", table_name="devices")
    op.drop_column("devices", "parent_device_id")
    op.drop_table("alarm_settings")
    op.drop_table("suppression_rules")
    op.drop_index("ix_active_alerts_parent_alert_id", table_name="active_alerts")
    op.drop_index("ix_active_alerts_state_triggered", table_name="active_alerts")
    op.drop_index("ix_active_alerts_open_dedup", table_name="active_alerts")
    op.drop_constraint("ck_active_alerts_cleared_reason", "active_alerts", type_="check")
    op.drop_constraint("ck_active_alerts_state", "active_alerts", type_="check")
    # Rows the old schema cannot hold: the estate-wide flood summary.
    op.execute("DELETE FROM active_alerts WHERE device_id IS NULL")
    # Suppressed alarms were not alarms to the old code: close them so the
    # old dashboards do not count them.
    op.execute("UPDATE active_alerts SET resolved_at = now() "
               "WHERE resolved_at IS NULL AND state = 'suppressed'")
    op.execute("""
        WITH ranked AS (
            SELECT id, row_number() OVER (PARTITION BY device_id, alert_rule_id
                                          ORDER BY triggered_at DESC, id DESC) AS n
            FROM active_alerts WHERE resolved_at IS NULL AND alert_rule_id IS NOT NULL
        )
        UPDATE active_alerts a SET resolved_at = now() FROM ranked
        WHERE ranked.id = a.id AND ranked.n > 1
    """)
    op.create_index("ix_active_alerts_unique_open", "active_alerts", ["device_id", "alert_rule_id"],
                    unique=True, postgresql_where=sa.text("resolved_at IS NULL"))
    op.alter_column("active_alerts", "device_id", nullable=False)
    for col in ("acknowledged_by", "acknowledged_at", "clear_message", "cleared_reason",
                "suppressed_by", "parent_alert_id", "last_seen_at", "first_seen_at", "count",
                "state"):
        op.drop_column("active_alerts", col)

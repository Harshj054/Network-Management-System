"""Threshold model v2: profiles, levels and bindings (Task 2.2, RFP #5, #8, #11).

Data step: every legacy alert rule metric except syslog_severity becomes a
profile, its rows become levels with reset = set (decision 13: today's
behaviour, unchanged) and the profile is bound to the whole estate.
`alert_rules` itself is kept and no longer evaluated under ALARM_ENGINE=v2.

Open legacy alarms are handed to the threshold engine: they take its
de-duplication key, and where a device had two open (warning and critical
for one metric) only the more severe stays open, since v2 keeps one alarm
per object.

Revision ID: b4d6f8a0c2e4
Revises: a3c5e7f9b1d2
"""
import sqlalchemy as sa
from alembic import op

revision = "b4d6f8a0c2e4"
down_revision = "a3c5e7f9b1d2"
branch_labels = None
depends_on = None

NAMES = {"cpu_utilization": "CPU utilisation", "memory_utilization": "Memory utilisation",
         "storage_used_pct": "Disk used", "cpu_load": "CPU core load"}
RANK = {"critical": 4, "major": 3, "minor": 2, "warning": 1}


def upgrade() -> None:
    op.create_table(
        "threshold_profiles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("metric_name", sa.String(100), nullable=False),
        sa.Column("polarity", sa.String(10), nullable=False, server_default="rising"),
        sa.Column("set_message", sa.Text(), nullable=True),
        sa.Column("reset_message", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("polarity IN ('rising','falling')", name="ck_threshold_profile_polarity"),
    )
    op.create_table(
        "threshold_levels",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("profile_id", sa.Integer(),
                  sa.ForeignKey("threshold_profiles.id", ondelete="CASCADE"), nullable=False),
        sa.Column("severity", sa.String(10), nullable=False),
        sa.Column("set_value", sa.Float(), nullable=False),
        sa.Column("reset_value", sa.Float(), nullable=False),
        sa.UniqueConstraint("profile_id", "severity", name="uq_threshold_level_severity"),
        sa.CheckConstraint("severity IN ('critical','major','minor','warning')",
                           name="ck_threshold_level_severity"),
    )
    op.create_index("ix_threshold_levels_profile_id", "threshold_levels", ["profile_id"])
    op.create_table(
        "threshold_bindings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("profile_id", sa.Integer(),
                  sa.ForeignKey("threshold_profiles.id", ondelete="RESTRICT"), nullable=True),
        sa.Column("scope_type", sa.String(10), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("target", sa.String(255), nullable=True),
        sa.Column("metric_name", sa.String(100), nullable=False),
        sa.Column("mode", sa.String(10), nullable=False, server_default="apply"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("scope_type IN ('global','critical','group','branch','device')",
                           name="ck_threshold_binding_scope"),
        sa.CheckConstraint("mode IN ('apply','disable')", name="ck_threshold_binding_mode"),
        sa.CheckConstraint("mode = 'disable' OR profile_id IS NOT NULL",
                           name="ck_threshold_binding_profile"),
        sa.CheckConstraint("target IS NULL OR scope_type = 'device'",
                           name="ck_threshold_binding_target"),
        sa.CheckConstraint("(scope_type IN ('global','critical')) = (scope_id IS NULL)",
                           name="ck_threshold_binding_scope_id"),
    )
    op.create_index("ix_threshold_bindings_profile_id", "threshold_bindings", ["profile_id"])
    op.execute("""
        CREATE UNIQUE INDEX uq_threshold_binding_key ON threshold_bindings
            (metric_name, scope_type, coalesce(scope_id, 0), coalesce(target, ''))
    """)

    # ── data: alert_rules -> profiles ──
    conn = op.get_bind()
    rules = conn.execute(sa.text(
        "SELECT id, metric_name, operator, threshold, lower(severity) FROM alert_rules "
        "WHERE metric_name <> 'syslog_severity' ORDER BY metric_name, id")).all()
    by_metric: dict[str, list] = {}
    for r in rules:
        by_metric.setdefault(r[1], []).append(r)
    for metric, rows in by_metric.items():
        ops = {r[2] for r in rows}
        if ops <= {">", ">="}:
            polarity = "rising"
        elif ops <= {"<", "<="}:
            polarity = "falling"
        else:
            continue   # "=" or mixed: no threshold equivalent; left to the legacy engine
        levels: dict[str, float] = {}
        for _, _, _, threshold, severity in rows:
            if severity not in RANK:
                continue
            if severity in levels:
                levels[severity] = (max if polarity == "rising" else min)(levels[severity], threshold)
            else:
                levels[severity] = threshold
        if not levels:
            continue
        name = NAMES.get(metric, metric.replace("_", " ").capitalize())
        pid = conn.execute(sa.text(
            "INSERT INTO threshold_profiles (name, description, metric_name, polarity) "
            "VALUES (:n, :d, :m, :p) RETURNING id"),
            {"n": name, "d": "Migrated from the legacy alert rules.", "m": metric, "p": polarity},
        ).scalar_one()
        for severity, value in levels.items():
            conn.execute(sa.text(
                "INSERT INTO threshold_levels (profile_id, severity, set_value, reset_value) "
                "VALUES (:p, :s, :v, :v)"), {"p": pid, "s": severity, "v": value})
        conn.execute(sa.text(
            "INSERT INTO threshold_bindings (profile_id, scope_type, metric_name, mode) "
            "VALUES (:p, 'global', :m, 'apply')"), {"p": pid, "m": metric})

    # ── data: open legacy alarms -> the threshold engine's keys ──
    migrated = list(by_metric)
    if migrated:
        conn.execute(sa.text("""
            WITH ranked AS (
                SELECT a.id, a.device_id, r.metric_name,
                       row_number() OVER (PARTITION BY a.device_id, r.metric_name
                           ORDER BY CASE a.severity WHEN 'critical' THEN 4 WHEN 'major' THEN 3
                                    WHEN 'minor' THEN 2 ELSE 1 END DESC, a.triggered_at DESC) AS n
                FROM active_alerts a JOIN alert_rules r ON r.id = a.alert_rule_id
                WHERE a.resolved_at IS NULL AND r.metric_name = ANY(:metrics)
            )
            UPDATE active_alerts a SET
                source = 'threshold',
                dedup_key = 'threshold:' || ranked.device_id || ':' || ranked.metric_name || ':',
                metric_name = ranked.metric_name,
                resolved_at = CASE WHEN ranked.n > 1 THEN now() ELSE NULL END
            FROM ranked WHERE ranked.id = a.id
        """), {"metrics": migrated})


def downgrade() -> None:
    op.execute("""
        UPDATE active_alerts SET source = 'rule',
            dedup_key = 'rule:' || device_id || ':alert_rule:' || alert_rule_id || ':'
        WHERE source = 'threshold' AND alert_rule_id IS NOT NULL
    """)
    op.drop_index("uq_threshold_binding_key", table_name="threshold_bindings")
    op.drop_index("ix_threshold_bindings_profile_id", table_name="threshold_bindings")
    op.drop_table("threshold_bindings")
    op.drop_index("ix_threshold_levels_profile_id", table_name="threshold_levels")
    op.drop_table("threshold_levels")
    op.drop_table("threshold_profiles")

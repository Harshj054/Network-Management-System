"""K1 alarm contract: source, dedup key, object labels and value on alarms,
and the five severities as a CHECK (step 2.0).

Existing rows only use critical and warning, so no value is rewritten.

Revision ID: a3c5e7f9b1d2
Revises: f2a3b4c5d6e7
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a3c5e7f9b1d2"
down_revision = "f2a3b4c5d6e7"
branch_labels = None
depends_on = None

SEVERITIES = "('critical','major','minor','warning','info')"


def upgrade() -> None:
    op.add_column("active_alerts", sa.Column("source", sa.String(20), nullable=False,
                                             server_default="rule"))
    op.add_column("active_alerts", sa.Column("dedup_key", sa.String(200), nullable=True))
    op.add_column("active_alerts", sa.Column("labels", JSONB(), nullable=False,
                                             server_default="{}"))
    op.add_column("active_alerts", sa.Column("metric_name", sa.String(100), nullable=True))
    op.add_column("active_alerts", sa.Column("value", sa.Float(), nullable=True))

    # Syslog rows were the ones without a rule. Each old syslog row keeps a
    # key of its own: they were never de-duplicated and are not merged now.
    op.execute("UPDATE active_alerts SET source = 'syslog' WHERE alert_rule_id IS NULL")
    op.execute("""
        UPDATE active_alerts a SET
            dedup_key = 'rule:' || a.device_id || ':alert_rule:' || a.alert_rule_id || ':',
            metric_name = r.metric_name
        FROM alert_rules r
        WHERE r.id = a.alert_rule_id
    """)
    op.execute("""
        UPDATE active_alerts SET dedup_key = 'syslog:' || device_id || ':' || lower(severity)
                                            || ':' || 'legacy-' || id
        WHERE dedup_key IS NULL
    """)
    op.execute("UPDATE active_alerts SET severity = lower(severity) WHERE severity <> lower(severity)")
    op.execute("UPDATE alert_rules SET severity = lower(severity) WHERE severity <> lower(severity)")
    op.execute("UPDATE active_alerts SET severity = 'major' WHERE severity = 'error'")
    op.execute("UPDATE alert_rules SET severity = 'major' WHERE severity = 'error'")
    op.create_check_constraint("ck_active_alerts_severity", "active_alerts",
                               f"severity IN {SEVERITIES}")
    op.create_check_constraint("ck_alert_rules_severity", "alert_rules",
                               f"severity IN {SEVERITIES}")
    op.create_index("ix_active_alerts_source_open", "active_alerts", ["source"],
                    postgresql_where=sa.text("resolved_at IS NULL"))


def downgrade() -> None:
    op.drop_index("ix_active_alerts_source_open", table_name="active_alerts")
    op.drop_constraint("ck_alert_rules_severity", "alert_rules", type_="check")
    op.drop_constraint("ck_active_alerts_severity", "active_alerts", type_="check")
    for col in ("value", "metric_name", "labels", "dedup_key", "source"):
        op.drop_column("active_alerts", col)

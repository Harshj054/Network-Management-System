"""Partition raw `metrics` by day (IST), so retention is DROP TABLE.

Deleting ~7.5 M rows a day row by row bloats the table and competes with
the poller's inserts; dropping a day's partition is instant.

The existing table is not copied. It is renamed and attached as the first
partition, covering everything up to the next IST midnight, so the
migration takes seconds (one validation scan) however large it is. It is
dropped by retention like any other partition once its newest row is past
the raw retention period.

Run with the poller stopped (it is the only writer). A DEFAULT partition
catches any row with no daily partition, so an insert never fails because
the rollup worker has not created tomorrow's table yet.

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
"""
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from alembic import op

revision = "f2a3b4c5d6e7"
down_revision = "e1f2a3b4c5d6"
branch_labels = None
depends_on = None

IST = timezone(timedelta(hours=5, minutes=30))
DAYS_AHEAD = 7

INDEXES = {
    "ix_metrics_device_time": "(device_id, timestamp)",
    "ix_metrics_uptime_lookup": "(device_id, metric_name, timestamp DESC)",
    "ix_metrics_name_time": "(metric_name, timestamp DESC)",
}

COLUMNS = """
    timestamp timestamptz NOT NULL,
    device_id integer NOT NULL,
    metric_name varchar(100) NOT NULL,
    metric_value double precision NOT NULL,
    labels jsonb NOT NULL DEFAULT '{}'::jsonb,
    label_hash varchar(16) NOT NULL DEFAULT ''
"""


def _ist_midnight_after(at: datetime) -> datetime:
    local = at.astimezone(IST)
    return datetime(local.year, local.month, local.day, tzinfo=IST) + timedelta(days=1)


def _name(day: datetime) -> str:
    return "metrics_p" + day.astimezone(IST).strftime("%Y%m%d")


def _lit(at: datetime) -> str:
    return at.astimezone(IST).isoformat()


def _is_partitioned(conn) -> bool:
    return bool(conn.execute(sa.text(
        "SELECT 1 FROM pg_partitioned_table WHERE partrelid = 'metrics'::regclass"
    )).scalar())


def upgrade() -> None:
    conn = op.get_bind()
    if _is_partitioned(conn):
        return
    conn.execute(sa.text("LOCK TABLE metrics IN ACCESS EXCLUSIVE MODE"))
    newest = conn.execute(sa.text("SELECT max(timestamp) FROM metrics")).scalar()
    now = datetime.now(timezone.utc)
    bound = _ist_midnight_after(max(now, newest) if newest else now)

    conn.execute(sa.text("ALTER TABLE metrics RENAME TO metrics_legacy"))
    conn.execute(sa.text("ALTER TABLE metrics_legacy RENAME CONSTRAINT metrics_pkey TO metrics_legacy_pkey"))
    for ix in INDEXES:
        conn.execute(sa.text(f"ALTER INDEX IF EXISTS {ix} RENAME TO {ix}_legacy"))

    conn.execute(sa.text(f"""
        CREATE TABLE metrics ({COLUMNS},
            CONSTRAINT metrics_pkey PRIMARY KEY (timestamp, device_id, metric_name, label_hash)
        ) PARTITION BY RANGE (timestamp)
    """))
    # Created on the parent before attaching, so the legacy table's own
    # matching indexes are adopted rather than rebuilt.
    for ix, cols in INDEXES.items():
        conn.execute(sa.text(f"CREATE INDEX {ix} ON metrics {cols}"))
    # DDL takes no bind parameters; the bounds are literals we computed.
    conn.execute(sa.text(
        f"ALTER TABLE metrics ATTACH PARTITION metrics_legacy "
        f"FOR VALUES FROM (MINVALUE) TO ('{_lit(bound)}')"
    ))
    conn.execute(sa.text("CREATE TABLE metrics_default PARTITION OF metrics DEFAULT"))
    for i in range(DAYS_AHEAD):
        start = bound + timedelta(days=i)
        conn.execute(sa.text(
            f"CREATE TABLE {_name(start)} PARTITION OF metrics "
            f"FOR VALUES FROM ('{_lit(start)}') TO ('{_lit(start + timedelta(days=1))}')"
        ))


def downgrade() -> None:
    conn = op.get_bind()
    if not _is_partitioned(conn):
        return
    conn.execute(sa.text("LOCK TABLE metrics IN ACCESS EXCLUSIVE MODE"))
    conn.execute(sa.text(f"CREATE TABLE metrics_plain ({COLUMNS})"))
    conn.execute(sa.text(
        "INSERT INTO metrics_plain (timestamp, device_id, metric_name, metric_value, labels, label_hash) "
        "SELECT timestamp, device_id, metric_name, metric_value, labels, label_hash FROM metrics"
    ))
    conn.execute(sa.text("DROP TABLE metrics CASCADE"))
    conn.execute(sa.text("ALTER TABLE metrics_plain RENAME TO metrics"))
    conn.execute(sa.text(
        "ALTER TABLE metrics ADD CONSTRAINT metrics_pkey "
        "PRIMARY KEY (timestamp, device_id, metric_name, label_hash)"
    ))
    for ix, cols in INDEXES.items():
        conn.execute(sa.text(f"CREATE INDEX {ix} ON metrics {cols}"))

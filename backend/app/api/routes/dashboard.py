"""Aggregates for the operations dashboard.

One endpoint rather than a dozen, and all of it computed in PostgreSQL. The
page previously pulled the whole device list -- 763 rows with their
credentials -- and derived its headline numbers in the browser, which meant
the dashboard's cost grew with the estate and none of the analytical panels
could exist at all: a top-10-by-CPU needs the latest sample for every
device, and a trend needs a time bucket, neither of which the client has.

Two scopes are reported separately, because mixing them makes both useless:

  monitored  devices whose SNMP agent answers. There are 18 of these and
             they are the only ones producing CPU, memory, storage,
             interface and process data.
  estate     every device the discovery scanner has ever seen, 763 of them.
             For 745 the only fact available is whether they answer a ping.

Rolling "SNMP coverage" into one 2% figure hides that the monitored estate
is actually in good shape.
"""

from __future__ import annotations

import asyncio
import math
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.alarms.queries import OPEN_SQL, open_sql
from app.api.deps import OPERATIONS_ROLES, require_role
from app.collection.loaders import estate_slowest_interval
from app.core.access import allowed_device_ids, group_scope_ids
from app.core.database import AsyncSessionLocal, get_db
from app.models.user import User

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

# The poller writes every ~30s and several of these queries scan a 17GB
# table, so a short shared cache keeps a reloading browser (or three people
# watching the same wallboard) from multiplying that cost. Keyed by window.
_CACHE: dict[tuple, tuple[float, dict]] = {}
_CACHE_TTL_SECONDS = 25
# The rail polls every 30s from every page; a few seconds of sharing is plenty.
_PULSE_CACHE: dict[int, tuple[float, dict]] = {}
_PULSE_TTL_SECONDS = 10

# Metrics the trend chart averages. Naming them lets PostgreSQL skip the
# interface and process rows, which outnumber these roughly 200 to 1.
_TREND_METRICS = ("cpu_utilization", "memory_utilization", "uptime")

# How far back "latest value" may reach before a device is treated as not
# reporting. Matches the device page's own staleness rule. It is a floor:
# with polling policies a device may legitimately be polled up to hourly,
# so the window widens to two of the slowest configured intervals.
_FRESH_MINUTES = 60
# Throughput needs two counter samples inside its window.
_THROUGHPUT_MINUTES = 15
_WINDOW_CACHE: tuple[float, int, int] | None = None


async def _windows() -> tuple[int, int]:
    """(freshness minutes, throughput minutes) for the schedules in force."""
    global _WINDOW_CACHE
    now = time.monotonic()
    if _WINDOW_CACHE and now - _WINDOW_CACHE[0] < 60:
        return _WINDOW_CACHE[1], _WINDOW_CACHE[2]
    fresh, through = _FRESH_MINUTES, _THROUGHPUT_MINUTES
    try:
        async with AsyncSessionLocal() as s:
            slow_sys = await estate_slowest_interval(s, ("system", "storage"))
            slow_if = await estate_slowest_interval(s, ("interfaces",))
        fresh = max(_FRESH_MINUTES, math.ceil(2 * slow_sys / 60))
        through = max(_THROUGHPUT_MINUTES, math.ceil(2.5 * slow_if / 60))
    except Exception:
        pass
    _WINDOW_CACHE = (now, fresh, through)
    return fresh, through


def _in_scope(ids: list[int] | None, column: str, lead: str = "AND") -> str:
    """SQL restricting a query to an account's devices. Nothing when unrestricted.

    Added as text rather than as `:ids IS NULL OR ...` so that the unrestricted
    query, which is the one that scans a 17GB table, keeps its exact plan.
    """
    return "" if ids is None else f"{lead} {column} = ANY(:ids)"


def _ids(ids: list[int] | None) -> dict:
    return {} if ids is None else {"ids": ids}


async def _rows(session: AsyncSession, sql: str, **params) -> list[dict]:
    result = await session.execute(text(sql), params)
    return [dict(r) for r in result.mappings()]


async def _one(session: AsyncSession, sql: str, **params) -> dict:
    rows = await _rows(session, sql, **params)
    return rows[0] if rows else {}


# ── Individual aggregates ────────────────────────────────────────────────
# Each takes its own session: they are gathered concurrently, and a single
# AsyncSession is not safe to share across concurrent statements.

async def _device_counts(ids=None) -> dict:
    async with AsyncSessionLocal() as s:
        return await _one(s, f"""
            SELECT
              count(*)                                                    AS estate_total,
              count(*) FILTER (WHERE status = 'up')                       AS estate_up,
              count(*) FILTER (WHERE status = 'down')                     AS estate_down,
              count(*) FILTER (WHERE status NOT IN ('up','down'))         AS estate_unknown,
              count(*) FILTER (WHERE snmp_status = 'on')                  AS monitored_total,
              count(*) FILTER (WHERE snmp_status = 'on' AND status='up')  AS monitored_up,
              count(*) FILTER (WHERE snmp_status = 'on' AND status<>'up') AS monitored_down
            FROM devices {_in_scope(ids, "id", "WHERE")}
        """, **_ids(ids))


async def _composition(ids=None) -> dict:
    # Sequential within the session: an AsyncSession runs one statement at a
    # time, and gathering on a shared one raises IllegalStateChangeError.
    # These three are index-only counts over 763 rows, so the saving from
    # overlapping them would not be measurable anyway.
    async with AsyncSessionLocal() as s:
        vendor = await _rows(s, f"""
                SELECT coalesce(nullif(btrim(vendor), ''), 'Unidentified') AS name,
                       count(*) AS value
                FROM devices WHERE snmp_status = 'on' {_in_scope(ids, "id")}
                GROUP BY 1 ORDER BY 2 DESC, 1
        """, **_ids(ids))
        dtype = await _rows(s, f"""
                SELECT coalesce(device_type, 'unclassified') AS name, count(*) AS value
                FROM devices WHERE snmp_status = 'on' {_in_scope(ids, "id")}
                GROUP BY 1 ORDER BY 2 DESC, 1
        """, **_ids(ids))
        os_info = await _rows(s, f"""
                -- "Linux 6.8.0 (Ubuntu)" and "Linux 5.15.0 (Ubuntu)" are the
                -- same platform for composition purposes; the build number
                -- would give 18 slices of one device each.
                SELECT split_part(coalesce(nullif(btrim(os_info), ''), 'Unknown'), ' ', 1) AS name,
                       count(*) AS value
                FROM devices WHERE snmp_status = 'on' {_in_scope(ids, "id")}
                GROUP BY 1 ORDER BY 2 DESC, 1
        """, **_ids(ids))
    return {"vendor": vendor, "device_type": dtype, "platform": os_info}


async def _alerts(hours: int = 168, ids=None) -> dict:
    async with AsyncSessionLocal() as s:
        counts = await _one(s, f"""
                SELECT
                  count(*)                                          AS total,
                  count(*) FILTER (WHERE lower(severity)='critical') AS critical,
                  count(*) FILTER (WHERE lower(severity)='major')    AS major,
                  count(*) FILTER (WHERE lower(severity)='minor')    AS minor,
                  count(*) FILTER (WHERE lower(severity)='warning')  AS warning,
                  count(*) FILTER (WHERE lower(severity) NOT IN ('critical','major','minor','warning')) AS other
                FROM active_alerts WHERE {OPEN_SQL} {_in_scope(ids, "device_id")}
        """, **_ids(ids))
        # Shown as "+N suppressed" beside the counts; never added to them.
        suppressed = await _one(s, f"""
                SELECT count(*) AS suppressed FROM active_alerts
                WHERE resolved_at IS NULL AND state = 'suppressed' {_in_scope(ids, "device_id")}
        """, **_ids(ids))
        counts["suppressed"] = suppressed.get("suppressed") or 0
        recent = await _rows(s, f"""
                SELECT a.id, a.message, a.severity, a.triggered_at,
                       d.id AS device_id, d.ip_address,
                       coalesce(nullif(btrim(d.display_name), ''), nullif(btrim(d.hostname), ''), d.ip_address) AS name
                FROM active_alerts a JOIN devices d ON d.id = a.device_id
                WHERE {open_sql('a')} {_in_scope(ids, "a.device_id")}
                ORDER BY
                  CASE lower(a.severity) WHEN 'critical' THEN 0 WHEN 'major' THEN 1
                       WHEN 'minor' THEN 2 WHEN 'warning' THEN 3 ELSE 4 END,
                  a.triggered_at DESC
                LIMIT 8
        """, **_ids(ids))
        trend = await _rows(s, f"""
                SELECT date_trunc('hour', triggered_at) AS bucket,
                       count(*) FILTER (WHERE lower(severity)='critical') AS critical,
                       count(*) FILTER (WHERE lower(severity)='major')    AS major,
                       count(*) FILTER (WHERE lower(severity)='minor')    AS minor,
                       count(*) FILTER (WHERE lower(severity)='warning')  AS warning
                FROM active_alerts
                WHERE triggered_at > now() - make_interval(hours => :hours)
                  AND state <> 'suppressed' AND coalesce(suppressed_by, '') = ''
                  AND source <> 'flood'
                  {_in_scope(ids, "device_id")}
                GROUP BY 1 ORDER BY 1
        """, hours=hours, **_ids(ids))
    return {"counts": counts, "recent": recent, "trend": trend}


async def _trend(hours: int, ids=None) -> list[dict]:
    """Reporting coverage and estate-average utilisation, per bucket.

    Bucketed by hour beyond a day and by 5 minutes below it, so a 1h window
    is not a single point and a 7d window is not 2000 of them.
    """
    bucket = "minute" if hours <= 6 else "hour"
    divisor = 5 if bucket == "minute" else 1
    async with AsyncSessionLocal() as s:
        return await _rows(s, f"""
            SELECT
              to_timestamp(
                floor(extract(epoch FROM date_trunc('{bucket}', timestamp)) / ({divisor} * 60))
                * ({divisor} * 60)
              ) AS bucket,
              count(DISTINCT device_id) AS reporting,
              round(avg(metric_value) FILTER (WHERE metric_name='cpu_utilization')::numeric, 1)    AS cpu,
              round(avg(metric_value) FILTER (WHERE metric_name='memory_utilization')::numeric, 1) AS memory
            FROM metrics
            WHERE timestamp > now() - make_interval(hours => :hours)
              AND metric_name = ANY(:names)
              {_in_scope(ids, "device_id")}
            GROUP BY 1 ORDER BY 1
        """, hours=hours, names=list(_TREND_METRICS), **_ids(ids))


async def _top_utilisation(ids=None) -> dict:
    """Latest CPU / memory / fullest-volume per device, highest first.

    DISTINCT ON over a bounded window gives the newest sample per device
    without a correlated subquery per row.
    """
    fresh, _ = await _windows()
    async with AsyncSessionLocal() as s:
        cpu = await _rows(s, f"""
                SELECT DISTINCT ON (m.device_id)
                       m.device_id, m.metric_value AS value, m.timestamp,
                       coalesce(nullif(btrim(d.display_name), ''), nullif(btrim(d.hostname), ''), d.ip_address) AS name,
                       d.ip_address, d.device_type
                FROM metrics m JOIN devices d ON d.id = m.device_id
                WHERE m.metric_name = 'cpu_utilization'
                  AND m.timestamp > now() - make_interval(mins => :fresh)
                  {_in_scope(ids, "m.device_id")}
                ORDER BY m.device_id, m.timestamp DESC
        """, fresh=fresh, **_ids(ids))
        mem = await _rows(s, f"""
                SELECT DISTINCT ON (m.device_id)
                       m.device_id, m.metric_value AS value, m.timestamp,
                       coalesce(nullif(btrim(d.display_name), ''), nullif(btrim(d.hostname), ''), d.ip_address) AS name,
                       d.ip_address, d.device_type
                FROM metrics m JOIN devices d ON d.id = m.device_id
                WHERE m.metric_name = 'memory_utilization'
                  AND m.timestamp > now() - make_interval(mins => :fresh)
                  {_in_scope(ids, "m.device_id")}
                ORDER BY m.device_id, m.timestamp DESC
        """, fresh=fresh, **_ids(ids))
        disk = await _rows(s, f"""
                -- Fullest volume per device, not every volume: a host with
                -- 103 mounts would otherwise fill the whole panel.
                SELECT DISTINCT ON (device_id) device_id, name, ip_address, value, mount
                FROM (
                  SELECT DISTINCT ON (m.device_id, m.label_hash)
                         m.device_id, m.metric_value AS value,
                         m.labels->>'mount' AS mount,
                         coalesce(nullif(btrim(d.display_name), ''), nullif(btrim(d.hostname), ''), d.ip_address) AS name,
                         d.ip_address
                  FROM metrics m JOIN devices d ON d.id = m.device_id
                  WHERE m.metric_name = 'storage_used_pct'
                    AND m.labels->>'type' = 'disk'
                    AND m.timestamp > now() - make_interval(mins => :fresh)
                    {_in_scope(ids, "m.device_id")}
                  ORDER BY m.device_id, m.label_hash, m.timestamp DESC
                ) latest
                ORDER BY device_id, value DESC
        """, fresh=fresh, **_ids(ids))

    def top(rows, n=6):
        return sorted(rows, key=lambda r: r["value"] or 0, reverse=True)[:n]

    return {"cpu": top(cpu), "memory": top(mem), "storage": top(disk)}


async def _throughput(ids=None) -> list[dict]:
    """Busiest interfaces, as a rate derived from the octet counters.

    IF-MIB gives monotonic counters, not rates, so the rate is the change
    across the window divided by its real elapsed seconds. Counters reset
    when an agent restarts and wrap at 2^32, both of which produce a
    negative delta -- those rows are dropped rather than charted as a
    spike, which is what a naive last-minus-first would show.
    """
    _, window = await _windows()
    async with AsyncSessionLocal() as s:
        return await _rows(s, f"""
            WITH w AS (
              SELECT m.device_id, m.label_hash, m.metric_name,
                     m.labels->>'interface' AS iface,
                     first_value(m.metric_value) OVER win  AS first_v,
                     last_value(m.metric_value)  OVER win  AS last_v,
                     first_value(m.timestamp)    OVER win  AS first_t,
                     last_value(m.timestamp)     OVER win  AS last_t
              FROM metrics m
              WHERE m.metric_name IN ('if_in_bytes','if_out_bytes')
                AND m.timestamp > now() - make_interval(mins => :window)
                {_in_scope(ids, "m.device_id")}
              WINDOW win AS (
                PARTITION BY m.device_id, m.label_hash, m.metric_name
                ORDER BY m.timestamp
                ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
              )
            ), rate AS (
              SELECT DISTINCT device_id, iface, metric_name,
                     (last_v - first_v) / NULLIF(extract(epoch FROM last_t - first_t), 0) AS bps
              FROM w
              WHERE last_v >= first_v AND last_t > first_t
            )
            SELECT r.device_id, r.iface,
                   coalesce(nullif(btrim(d.display_name), ''), nullif(btrim(d.hostname), ''), d.ip_address) AS name,
                   d.ip_address,
                   round(coalesce(sum(r.bps) FILTER (WHERE r.metric_name='if_in_bytes'), 0)::numeric, 0)  AS in_bps,
                   round(coalesce(sum(r.bps) FILTER (WHERE r.metric_name='if_out_bytes'), 0)::numeric, 0) AS out_bps
            FROM rate r JOIN devices d ON d.id = r.device_id
            WHERE r.iface IS NOT NULL
            GROUP BY 1, 2, 3, 4
            HAVING sum(r.bps) > 0
            ORDER BY sum(r.bps) DESC
            LIMIT 8
        """, window=window, **_ids(ids))


async def _poller_health(ids=None) -> dict:
    async with AsyncSessionLocal() as s:
        return await _one(s, f"""
            SELECT
              max(timestamp)                                       AS last_sample_at,
              count(*)                                             AS samples_last_hour,
              count(DISTINCT device_id)                            AS devices_reporting,
              count(DISTINCT metric_name)                          AS metric_kinds
            FROM metrics WHERE timestamp > now() - interval '1 hour'
              {_in_scope(ids, "device_id")}
        """, **_ids(ids))


async def _side_counts(ids=None) -> dict:
    async with AsyncSessionLocal() as s:
        return await _one(s, f"""
            SELECT
              (SELECT count(*) FROM credentials)                   AS credentials,
              (SELECT count(*) FROM topology_links
                 {_in_scope(ids, "source_device_id", "WHERE")}
                 {_in_scope(ids, "target_device_id")})             AS topology_links,
              (SELECT count(*) FROM installed_software
                 {_in_scope(ids, "device_id", "WHERE")})           AS software_rows,
              (SELECT count(DISTINCT device_id) FROM installed_software
                 {_in_scope(ids, "device_id", "WHERE")})           AS software_devices,
              (SELECT count(*) FROM syslogs
                 WHERE timestamp > now() - interval '24 hours'
                 {_in_scope(ids, "device_id")})                    AS syslog_24h
        """, **_ids(ids))


async def _compliance() -> dict:
    """Latest compliance run, if the compliance worker has ever produced one."""
    async with AsyncSessionLocal() as s:
        try:
            # The run row already carries per-check outcomes, which is the
            # headline worth showing: "8 checks failing" is actionable where
            # a finding count rises with the size of the estate.
            latest = await _one(s, """
                SELECT id, started_at, finished_at, devices_evaluated,
                       checks_evaluated, checks_passing, checks_warning,
                       checks_failing, checks_waived
                FROM compliance_runs ORDER BY started_at DESC LIMIT 1
            """)
            if not latest:
                return {}
            latest["critical"] = (await _one(s, """
                SELECT count(*) AS n FROM compliance_findings
                WHERE run_id = :rid AND status = 'fail' AND lower(severity) = 'critical'
            """, rid=latest["id"])).get("n", 0)
            latest["trend"] = await _rows(s, """
                SELECT started_at, checks_failing, checks_passing
                FROM compliance_runs ORDER BY started_at DESC LIMIT 14
            """)
            latest["trend"].reverse()
            return latest
        except Exception:
            # The compliance tables are optional; the dashboard is not the
            # place to fail because an unrelated feature is not installed.
            return {}


async def _no_compliance() -> dict:
    return {}


@router.get("/pulse")
async def dashboard_pulse(
    user: User = Depends(require_role(OPERATIONS_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    """The three numbers the navigation rail shows, and nothing else.

    Deliberately not /summary with a short window: the rail is on every
    page and polls on a timer, and /summary scans a 17GB table. Everything
    here is an index-only count plus one bounded max(), so it stays in low
    milliseconds however long the estate runs.
    """
    hit = _PULSE_CACHE.get(user.id)
    if hit and time.monotonic() - hit[0] < _PULSE_TTL_SECONDS:
        return dict(hit[1])

    scope = await allowed_device_ids(db, user)
    ids = None if scope is None else sorted(scope)
    async with AsyncSessionLocal() as s:
        counts = await _one(s, f"""
            SELECT
              count(*) FILTER (WHERE snmp_status = 'on')                  AS monitored,
              count(*) FILTER (WHERE snmp_status = 'on' AND status='up')  AS monitored_up,
              count(*)                                                    AS estate
            FROM devices {_in_scope(ids, "id", "WHERE")}
        """, **_ids(ids))
        alerts = await _one(s, f"""
            SELECT count(*) AS total,
                   count(*) FILTER (WHERE lower(severity)='critical') AS critical
            FROM active_alerts WHERE {OPEN_SQL} {_in_scope(ids, "device_id")}
        """, **_ids(ids))
        last = await _one(s, f"""
            SELECT max(timestamp) AS last_sample_at
            FROM metrics WHERE timestamp > now() - interval '2 hours'
              {_in_scope(ids, "device_id")}
        """, **_ids(ids))
    payload = {
        "monitored": counts.get("monitored") or 0,
        "monitored_up": counts.get("monitored_up") or 0,
        "estate": counts.get("estate") or 0,
        "alerts": alerts.get("total") or 0,
        "alerts_critical": alerts.get("critical") or 0,
        "last_sample_at": last.get("last_sample_at"),
    }
    _PULSE_CACHE[user.id] = (time.monotonic(), payload)
    return dict(payload)


@router.get("/summary")
async def dashboard_summary(
    hours: int = Query(24, ge=1, le=168, description="Trend window, in hours."),
    group_id: int | None = Query(None, description="Only this group's devices."),
    branch_id: int | None = Query(None, description="Only this branch of the group."),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    # Cache is checked before scope resolution: for an unrestricted viewer a
    # warm hit must not re-walk the group membership table on every request.
    narrowed = user.restricted or group_id is not None
    cache_key = (hours, None if not narrowed else (user.id, group_id, branch_id))
    cached = _CACHE.get(cache_key)
    if cached and time.monotonic() - cached[0] < _CACHE_TTL_SECONDS:
        payload = dict(cached[1])
        payload["generated_at"] = datetime.now(timezone.utc).isoformat()
        return payload

    if group_id is not None:
        ids = sorted(await group_scope_ids(db, user, group_id, branch_id))
    else:
        scope = await allowed_device_ids(db, user)
        ids = None if scope is None else sorted(scope)

    (counts, composition, alerts, trend, top,
     throughput, poller, sides, compliance) = await asyncio.gather(
        _device_counts(ids), _composition(ids), _alerts(hours, ids), _trend(hours, ids),
        _top_utilisation(ids), _throughput(ids), _poller_health(ids), _side_counts(ids),
        # Estate-wide by nature: its findings name devices and accounts.
        _compliance() if ids is None else _no_compliance(),
    )

    monitored_total = counts.get("monitored_total") or 0
    estate_total = counts.get("estate_total") or 0
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_hours": hours,
        "monitored": {
            "total": monitored_total,
            "up": counts.get("monitored_up") or 0,
            "down": counts.get("monitored_down") or 0,
            "reporting": poller.get("devices_reporting") or 0,
        },
        "estate": {
            "total": estate_total,
            "up": counts.get("estate_up") or 0,
            "down": counts.get("estate_down") or 0,
            "unknown": counts.get("estate_unknown") or 0,
            "ping_only": max(estate_total - monitored_total, 0),
        },
        "alerts": alerts,
        "trend": trend,
        "top": top,
        "throughput": throughput,
        "composition": composition,
        "poller": poller,
        "counts": sides,
        "compliance": compliance,
    }
    now = time.monotonic()
    for key, (stored_at, _) in list(_CACHE.items()):
        if now - stored_at >= _CACHE_TTL_SECONDS:
            del _CACHE[key]
    _CACHE[cache_key] = (now, payload)
    return payload

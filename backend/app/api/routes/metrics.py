from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access import ensure_device_access
from app.core.database import get_db
from app.api.deps import get_current_user
from app.models.metric import Metric
from app.models.user import User
from app.schemas.metric import MetricPoint

router = APIRouter(prefix="/metrics", tags=["metrics"])


@router.get("/historical", response_model=list[MetricPoint])
async def get_historical_metrics(
    device_id: int = Query(...),
    metric_name: str | None = Query(None),
    metric_names: str | None = Query(
        None, description="Comma-separated metric names; takes precedence over metric_name."
    ),
    no_labels: bool = Query(
        False, description="Return only device-level series, excluding per-interface/mount/process rows."
    ),
    start_time: datetime | None = Query(None),
    end_time: datetime | None = Query(None),
    label_key: str | None = Query(None),
    label_value: str | None = Query(None),
    limit: int = Query(2000, le=10000),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Time series for one device.

    `limit` applies in SQL, so without a filter it is spent on whatever rows
    happen to sort first. A single poll of a 65-interface host writes ~400
    rows of which 3 are device-level, so an unfiltered 2000-row request
    covers about five poll cycles no matter how wide the requested window is
    -- the caller asks for 7 days and charts eleven minutes of it.

    `metric_names` and `no_labels` exist so a caller can ask for exactly the
    series it intends to plot and spend the limit on those. Both are
    additive; omitting them preserves the original behaviour.
    """
    await ensure_device_access(db, user, device_id)
    if start_time is None:
        start_time = datetime.now(timezone.utc) - timedelta(hours=1)
    if end_time is None:
        end_time = datetime.now(timezone.utc)

    query = (
        select(Metric)
        .where(Metric.device_id == device_id)
        .where(Metric.timestamp >= start_time)
        .where(Metric.timestamp <= end_time)
        .order_by(Metric.timestamp)
        .limit(limit)
    )

    wanted = [n.strip() for n in (metric_names or "").split(",") if n.strip()]
    if wanted:
        query = query.where(Metric.metric_name.in_(wanted))
    elif metric_name:
        query = query.where(Metric.metric_name == metric_name)

    # label_hash is "" exactly when labels is empty, and it is part of the
    # primary key, so this filter is indexed where a JSONB test would not be.
    if no_labels:
        query = query.where(Metric.label_hash == "")

    if label_key and label_value:
        query = query.where(Metric.labels[label_key].astext == label_value)

    result = await db.execute(query)
    return result.scalars().all()


@router.get("/latest/{device_id}")
async def get_latest_metrics(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Latest value of every series this device reports.

    DISTINCT ON picks the newest row per (metric_name, label_hash) rather
    than taking one poll cycle wholesale. Three problems with cycle-scoping,
    all of which this avoids:

      - An `ORDER BY timestamp DESC LIMIT n` had no tie-break, because every
        row a cycle writes shares one timestamp. Past n rows per cycle the
        response was an arbitrary subset and whole categories vanished.
      - A cycle that partially fails -- common on slow agents, where a walk
        can exceed its timeout -- drops the families it did not finish, so
        the page showed nothing rather than the last good reading.
      - The poller samples process tables every Nth cycle, since four walks
        over every running process is the most expensive and least
        time-sensitive thing it does. Under cycle-scoping the Processes tab
        would be empty on the other N-1 cycles.

    The window bounds staleness: a series nobody has reported inside it is
    left out instead of being presented as current.
    """
    await ensure_device_access(db, user, device_id)
    since = datetime.now(timezone.utc) - timedelta(minutes=60)
    result = await db.execute(
        select(Metric)
        .where(Metric.device_id == device_id)
        .where(Metric.timestamp >= since)
        .order_by(Metric.metric_name, Metric.label_hash, Metric.timestamp.desc())
        .distinct(Metric.metric_name, Metric.label_hash)
    )
    rows = result.scalars().all()
    if not rows:
        return {
            "aggregate": {}, "cores": [], "interfaces": [],
            "storage": [], "processes": [], "sensors": [], "polled_at": None,
        }
    newest = max(r.timestamp for r in rows)

    interfaces = {}
    storage = []
    processes = []
    cores = []
    # Vendor hardware readings -- a FortiGate's four die temperatures, say.
    # Labelled, so without a bucket of their own they fall through every
    # branch above and are silently dropped.
    sensors = []
    aggregate = {}

    for r in rows:
        lbl = r.labels or {}
        if r.metric_name.startswith("if_") and "interface" in lbl:
            iface = lbl["interface"]
            if iface not in interfaces:
                interfaces[iface] = {}
            if r.metric_name not in interfaces[iface]:
                interfaces[iface][r.metric_name] = r.metric_value
        elif r.metric_name.startswith("storage_") and "mount" in lbl:
            key = lbl["mount"]
            existing = next((s for s in storage if s["mount"] == key), None)
            if not existing:
                existing = {"mount": key, "type": lbl.get("type", "unknown")}
                storage.append(existing)
            if r.metric_name not in existing:
                existing[r.metric_name] = r.metric_value
        elif r.metric_name.startswith("proc_") and "process" in lbl:
            key = lbl.get("pid", "")
            existing = next((p for p in processes if p.get("pid") == key), None)
            if not existing:
                existing = {"pid": key, "name": lbl.get("process", "")}
                processes.append(existing)
            if r.metric_name not in existing:
                existing[r.metric_name] = r.metric_value
        elif r.metric_name == "cpu_load" and "core" in lbl:
            core_id = lbl["core"]
            if not any(c["core"] == core_id for c in cores):
                cores.append({"core": core_id, "load": r.metric_value})
        elif r.metric_name.endswith("_sensor") and "sensor" in lbl:
            key = lbl["sensor"]
            if not any(s["sensor"] == key for s in sensors):
                sensors.append({"sensor": key, "value": r.metric_value,
                                "metric": r.metric_name})
        elif not lbl and r.metric_name not in aggregate:
            aggregate[r.metric_name] = r.metric_value

    return {
        "aggregate": aggregate,
        "cores": sorted(cores, key=lambda x: int(x["core"])),
        "interfaces": [{"name": k, **v} for k, v in interfaces.items()],
        "storage": storage,
        "processes": sorted(processes, key=lambda x: x.get("proc_mem_kb", 0), reverse=True)[:30],
        "sensors": sorted(sensors, key=lambda x: x["sensor"]),
        # Lets the UI label the snapshot and show its age instead of implying
        # the numbers are live.
        "polled_at": newest.isoformat(),
    }


# ── Bandwidth ─────────────────────────────────────────────────────────────
#
# Octet counters are cumulative, so a throughput figure is a derivative:
# (counter_now - counter_before) / (t_now - t_before). Three things make
# that harder than the arithmetic suggests, and all three are handled in
# SQL rather than in the browser, because the alternative is shipping every
# raw counter sample for 65 interfaces to the client and differencing it
# there.
#
#   1. Counters wrap. A 32-bit counter resets to zero at 4.29 GB. A naive
#      difference then goes sharply negative and plots as a downward spike.
#      Where the poller got a 64-bit counter there is no practical wrap, but
#      the estate is mixed, so both widths are corrected for.
#   2. Counters also reset on reboot, which looks identical to a wrap for
#      one sample. The two are told apart by plausibility: a corrected delta
#      that implies more than TOP_SPEED_BPS is a reset, not a wrap, and the
#      sample is dropped rather than drawn as a spike that never happened.
#   3. Poll cycles are not evenly spaced. This estate's cycle runs ~125s but
#      varies, and a gap across a poller outage can be hours. Dividing by
#      the real elapsed time handles the first; GAP_SECONDS drops the second
#      so a restart does not average an hour of traffic into one bar.

# Sentinel for "sum every interface" -- distinct from an omitted parameter,
# which means "pick the busiest one for me".
ALL_INTERFACES = "__all__"

# Loopback is routinely the busiest counter on a server -- 1.6 Gbit/s on one
# host here -- and it is never what somebody opening a bandwidth chart wants
# to see, because none of it crosses a wire. It is excluded from the
# automatic pick only; it still appears in the breakdown and can be selected
# deliberately. Matched on name because ifType, which would say this
# properly, is not among the columns the poller collects.
_LOOPBACK_NAMES = ("lo", "lo0", "loopback")


def _is_loopback(name: str) -> bool:
    low = (name or "").strip().lower()
    return low in _LOOPBACK_NAMES or low.startswith("loopback") or "loopback interface" in low

COUNTER32_MAX = 2 ** 32
COUNTER64_MAX = 2 ** 64
# Nothing in this estate is faster than 10 Gbit/s. A corrected delta
# implying more than this is a counter reset being mistaken for a wrap.
TOP_SPEED_BPS = 10_000_000_000
# Two cycles at the current ~125s, rounded up. Beyond it the samples are on
# opposite sides of a gap and the average between them is meaningless.
GAP_SECONDS = 600


_BANDWIDTH_SQL = text("""
    WITH samples AS (
        SELECT
            timestamp,
            labels->>'interface' AS iface,
            metric_name,
            metric_value AS v,
            lag(metric_value) OVER w AS prev_v,
            EXTRACT(EPOCH FROM timestamp - lag(timestamp) OVER w) AS dt
        FROM metrics
        WHERE device_id = :device_id
          AND metric_name IN ('if_in_bytes', 'if_out_bytes')
          AND timestamp >= :start_time
          AND timestamp <= :end_time
        WINDOW w AS (
            PARTITION BY metric_name, labels->>'interface' ORDER BY timestamp
        )
    ),
    deltas AS (
        SELECT
            timestamp, iface, metric_name, dt,
            CASE
                WHEN v >= prev_v THEN v - prev_v
                -- Below the 32-bit ceiling on both sides, so the counter
                -- that wrapped was a 32-bit one.
                WHEN prev_v < :c32 AND v < :c32 THEN v + :c32 - prev_v
                ELSE v + :c64 - prev_v
            END AS delta
        FROM samples
        WHERE prev_v IS NOT NULL AND dt > 0 AND dt <= :gap
    )
    SELECT timestamp, iface, metric_name, (delta * 8.0 / dt) AS bps
    FROM deltas
    WHERE delta * 8.0 / dt <= :top
    ORDER BY timestamp
""")


@router.get("/bandwidth/{device_id}")
async def get_bandwidth(
    device_id: int,
    hours: int = Query(1, ge=1, le=168),
    interface: str | None = Query(
        None,
        description=(
            "One interface by name. Omit it to get the busiest interface in "
            f"the window, or pass {ALL_INTERFACES!r} to sum every interface."
        ),
    ),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Throughput over time for one device, plus a per-interface breakdown.

    Two things are returned together because the chart needs both: the
    series to plot, and the list of interfaces to offer as its filter. The
    breakdown is computed over the same window as the series, so the number
    beside an interface's name is the number the chart will show when it is
    picked -- not a live reading from a different instant.

    With no interface named the busiest one is charted, and the response
    says which in `summary.interface`. Summing every interface is available
    but is not the default, because on anything that forwards traffic the
    sum double-counts: a packet crossing a firewall is measured once
    inbound on the interface it arrived at and once outbound on the one it
    left by, so a 200 Mbit/s link reads as 400 Mbit/s of "device traffic".
    """
    await ensure_device_access(db, user, device_id)
    end_time = datetime.now(timezone.utc)
    start_time = end_time - timedelta(hours=hours)

    rows = (await db.execute(_BANDWIDTH_SQL, {
        "device_id": device_id,
        "start_time": start_time,
        "end_time": end_time,
        "c32": COUNTER32_MAX,
        "c64": COUNTER64_MAX,
        "gap": GAP_SECONDS,
        "top": TOP_SPEED_BPS,
    })).all()

    # Per-interface totals over the window. Computed before the series,
    # because with no interface named it is this breakdown that decides
    # which one gets charted.
    per_iface: dict[str, dict] = {}
    for ts, iface, metric_name, bps in rows:
        direction = "in" if metric_name == "if_in_bytes" else "out"
        stat = per_iface.setdefault(iface, {
            "name": iface, "in_bps": 0.0, "out_bps": 0.0,
            "peak_in_bps": 0.0, "peak_out_bps": 0.0, "samples": 0,
        })
        stat[f"{direction}_bps"] += bps
        stat[f"peak_{direction}_bps"] = max(stat[f"peak_{direction}_bps"], bps)
        stat["samples"] += 1

    # The accumulated values above are sums over every sample; what the
    # breakdown should show is the mean rate across the window.
    for stat in per_iface.values():
        n = max(stat.pop("samples") / 2, 1)   # one in and one out per cycle
        stat["in_bps"] /= n
        stat["out_bps"] /= n

    ranked = sorted(per_iface.values(),
                    key=lambda s: s["in_bps"] + s["out_bps"], reverse=True)

    if interface == ALL_INTERFACES:
        charted = None                      # sum every interface
    elif interface:
        charted = interface
    else:
        real = [r for r in ranked if not _is_loopback(r["name"])]
        pick = real or ranked          # a host with nothing but loopback
        charted = pick[0]["name"] if pick else None

    buckets: dict[datetime, dict] = {}
    for ts, iface, metric_name, bps in rows:
        if charted is not None and iface != charted:
            continue
        direction = "in" if metric_name == "if_in_bytes" else "out"
        b = buckets.setdefault(ts, {"time": ts.isoformat(), "in_bps": 0.0, "out_bps": 0.0})
        b[f"{direction}_bps"] += bps

    series = [buckets[k] for k in sorted(buckets)]

    # Link speeds, so a rate can be shown against the capacity of the line.
    speeds = (await db.execute(
        select(Metric.labels, Metric.metric_value)
        .where(Metric.device_id == device_id)
        .where(Metric.metric_name == "if_speed_bps")
        .where(Metric.timestamp >= end_time - timedelta(hours=1))
        .order_by(Metric.labels, Metric.timestamp.desc())
        .distinct(Metric.labels)
    )).all()
    for labels, value in speeds:
        name = (labels or {}).get("interface")
        if name in per_iface:
            per_iface[name]["speed_bps"] = value

    return {
        "interfaces": ranked,
        "series": series,
        "summary": {
            # What was actually charted, not what was asked for: None means
            # every interface summed, and the caller needs to be able to
            # label the chart without re-deriving the default.
            "interface": charted,
            "window_hours": hours,
            "peak_in_bps": max((p["in_bps"] for p in series), default=0.0),
            "peak_out_bps": max((p["out_bps"] for p in series), default=0.0),
            "avg_in_bps": (sum(p["in_bps"] for p in series) / len(series)) if series else 0.0,
            "avg_out_bps": (sum(p["out_bps"] for p in series) / len(series)) if series else 0.0,
            "points": len(series),
        },
    }

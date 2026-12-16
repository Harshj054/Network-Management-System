"""Availability, computed from recorded transitions.

Three rules decide every number here, and they are what make the figures
defensible in an audit rather than merely plausible:

1. A device is only "down" during periods the poller was watching. Our own
   restarts are excluded from both the downtime and the denominator, and
   reported separately as unobserved time. Counting them would record an
   estate-wide outage every time the service is upgraded.

2. Nothing is inferred before the first recorded transition. The transition
   log starts when this feature was deployed; a device's availability is
   reported over the part of the window we actually have evidence for, and
   the report says so rather than quietly treating silence as uptime.

3. For an SNMP device the inventory prefers the agent's own sysUpTime,
   because that is the device's real boot time and survives our outages.
   Our observed figure answers a different question -- how long we have
   seen it reachable -- and the two are labelled distinctly wherever both
   could appear.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# A run whose last_seen_at is older than this is treated as finished, so a
# poller that was killed does not claim to have been watching up to now.
# Comfortably above the 30s cycle, below any outage worth reporting.
STALE_RUN_SECONDS = 180


async def _rows(session: AsyncSession, sql: str, **p) -> list[dict]:
    result = await session.execute(text(sql), p)
    return [dict(r) for r in result.mappings()]


async def observation_gaps(
    session: AsyncSession, start: datetime, end: datetime, chain: tuple | None = None,
) -> list[dict]:
    """Periods inside [start, end] when no poller was running.

    Built by walking the poller_runs windows in order and reporting the
    space between them. A run still being extended counts up to now; one
    that stopped being extended counts only up to its last heartbeat.

    `chain` (Phase 10) is the set of pollers that may have watched a device
    -- node ids, None for the central poller. Without it only the central
    poller's windows count, which is what every caller meant before remote
    pollers existed. An OT edge's chain does not include central: time its
    stream was missing is unobserved ("unknown"), never "down".
    """
    if chain is None or tuple(chain) == (None,):
        where, params = "node_id IS NULL", {}
    else:
        ids = [c for c in chain if c is not None]
        central = "node_id IS NULL OR " if None in chain else ""
        where, params = f"({central}node_id = ANY(:nodes))", {"nodes": ids or [-1]}
    runs = await _rows(session, f"""
        SELECT started_at,
               CASE WHEN last_seen_at > now() - make_interval(secs => :stale)
                    THEN now() ELSE last_seen_at END AS ended_at
        FROM poller_runs
        WHERE last_seen_at >= :start AND started_at <= :end AND {where}
        ORDER BY started_at
    """, start=start, end=end, stale=STALE_RUN_SECONDS, **params)

    gaps: list[dict] = []
    cursor = start
    for run in runs:
        run_start = max(run["started_at"], start)
        run_end = min(run["ended_at"], end)
        if run_start > cursor:
            gaps.append({"from": cursor, "to": run_start,
                         "seconds": (run_start - cursor).total_seconds()})
        cursor = max(cursor, run_end)
    if cursor < end:
        gaps.append({"from": cursor, "to": end,
                     "seconds": (end - cursor).total_seconds()})
    # Sub-cycle gaps are the normal spacing between heartbeats, not outages.
    return [g for g in gaps if g["seconds"] > STALE_RUN_SECONDS]


async def observed_seconds(
    session: AsyncSession, start: datetime, end: datetime
) -> float:
    """Seconds inside the window that a poller was actually watching."""
    total = (end - start).total_seconds()
    gaps = await observation_gaps(session, start, end)
    return max(total - sum(g["seconds"] for g in gaps), 0.0)


async def device_chains(session: AsyncSession) -> dict[int, tuple]:
    """Per device, the pollers whose windows count for it (Phase 10).

    Empty when no remote poller or OT device exists, so a single-poller
    estate takes exactly the path it always did.
    """
    has_remote = (await session.execute(text(
        "SELECT EXISTS (SELECT 1 FROM poller_nodes) OR EXISTS "
        "(SELECT 1 FROM devices WHERE zone IS NOT NULL)"))).scalar()
    if not has_remote:
        return {}
    from app.pollers import assign
    placed = await assign.placements(session)
    # A device nobody can poll (an OT device without an edge) has no
    # observer at all: an empty chain means every second is unobserved.
    return {d: (p.chain or (-1,)) for d, p in placed.items() if p.chain != (None,)}


def _overlap(a0, a1, b0, b1) -> float:
    lo, hi = max(a0, b0), min(a1, b1)
    return max((hi - lo).total_seconds(), 0.0)


async def _timelines(
    session: AsyncSession, start: datetime, end: datetime,
    device_ids: list[int] | None = None,
) -> dict[int, list[tuple[datetime, datetime, str]]]:
    """Each device's state over the window, as contiguous segments.

    Reconstructed by taking the state the device was in when the window
    opened (the last transition at or before `start`) and then replaying
    the transitions inside it. A device with no transition at all gets an
    empty list, which is reported downstream as no evidence rather than as
    100% available.

    Separated from the measuring so that the window can be measured once
    whole and again in slices without reading the transition log twice.
    """
    scope = "AND device_id = ANY(:ids)" if device_ids else ""
    params = {"start": start, "end": end}
    if device_ids:
        params["ids"] = device_ids

    entry = {
        r["device_id"]: r["state"]
        for r in await _rows(session, f"""
            SELECT DISTINCT ON (device_id) device_id, state
            FROM device_state_changes
            WHERE changed_at <= :start {scope}
            ORDER BY device_id, changed_at DESC
        """, **params)
    }

    inside: dict[int, list[dict]] = {}
    for r in await _rows(session, f"""
        SELECT device_id, state, changed_at
        FROM device_state_changes
        WHERE changed_at > :start AND changed_at <= :end {scope}
        ORDER BY device_id, changed_at
    """, **params):
        inside.setdefault(r["device_id"], []).append(r)

    ids = set(entry) | set(inside)
    if device_ids:
        ids |= set(device_ids)

    out: dict[int, list[tuple[datetime, datetime, str]]] = {}
    for dev_id in ids:
        segments: list[tuple[datetime, datetime, str]] = []
        state = entry.get(dev_id)
        cursor = start
        for change in inside.get(dev_id, []):
            if state is not None:
                segments.append((cursor, change["changed_at"], state))
            cursor = change["changed_at"]
            state = change["state"]
        if state is not None:
            segments.append((cursor, end, state))
        out[dev_id] = segments
    return out


def _spans_overlap(s, e, spans) -> float:
    return sum(_overlap(s, e, a, b) for a, b in spans)


def _excluded(gaps, paused) -> list[tuple[datetime, datetime]]:
    """Observation gaps and maintenance pauses as one non-overlapping list,
    so time that is both is subtracted once."""
    from app.maintenance.service import merge
    return merge([(g["from"], g["to"]) for g in gaps] + list(paused or ()))


def _measure(segments, gaps, lo: datetime, hi: datetime, paused=None) -> dict:
    """One device's availability between `lo` and `hi`.

    Unobserved time inside each segment is subtracted from both the
    numerator and the denominator: we cannot claim the device was up or
    down over a period nobody was watching. Maintenance (`paused`, Task
    3.1) is subtracted the same way: the SLA clock does not run during a
    window, and a down period wholly inside one is not an outage.
    """
    up = down = 0.0
    outages = 0
    longest = 0.0
    maintenance = 0.0
    excluded = _excluded(gaps, paused) if paused else None
    gap_spans = [(g["from"], g["to"]) for g in gaps]
    for seg_start, seg_end, seg_state in segments:
        s, e = max(seg_start, lo), min(seg_end, hi)
        if e <= s:
            continue
        if excluded is None:
            unobserved = sum(_overlap(s, e, g["from"], g["to"]) for g in gaps)
            in_maint = 0.0
        else:
            unobserved = _spans_overlap(s, e, excluded)
            in_maint = max(unobserved - _spans_overlap(s, e, gap_spans), 0.0)
        maintenance += in_maint
        seconds = max((e - s).total_seconds() - unobserved, 0.0)
        if seg_state == "up":
            up += seconds
        elif seg_state == "down":
            if seconds <= 0 and in_maint > 0:
                continue
            down += seconds
            outages += 1
            longest = max(longest, (e - s).total_seconds())

    measured = up + down
    return {
        "observed_seconds": measured,
        "up_seconds": up,
        "down_seconds": down,
        "maintenance_seconds": maintenance,
        "availability_pct": round(up / measured * 100, 3) if measured > 0 else None,
        "outages": outages,
        "longest_outage_seconds": longest,
        "evidence": measured > 0,
    }


async def maintenance_pauses(session, start, end, device_ids=None) -> dict:
    """Per device, the maintenance periods that stop its SLA clock (Task 3.1)."""
    from app.maintenance.service import sla_pauses
    return await sla_pauses(session, start, end, device_ids)


async def device_availability(
    session: AsyncSession, start: datetime, end: datetime,
    device_ids: list[int] | None = None, exclude_maintenance: bool = True,
) -> dict[int, dict]:
    """Per-device availability over the window, keyed by device id.

    A device with no recorded transition is reported as having no evidence
    rather than as 100% available.
    """
    timelines = await _timelines(session, start, end, device_ids)
    gaps = await observation_gaps(session, start, end)
    pauses = await maintenance_pauses(session, start, end, device_ids) if exclude_maintenance else {}
    chains = await device_chains(session)

    gaps_by_chain: dict[tuple, list[dict]] = {(None,): gaps}
    out: dict[int, dict] = {}
    for dev_id, segments in timelines.items():
        chain = chains.get(dev_id, (None,))
        if chain not in gaps_by_chain:
            gaps_by_chain[chain] = await observation_gaps(session, start, end, chain)
        out[dev_id] = _measure(segments, gaps_by_chain[chain], start, end, pauses.get(dev_id))
    out["_window"] = {
        "start": start, "end": end,
        "observed_seconds": max(
            (end - start).total_seconds() - sum(g["seconds"] for g in gaps), 0.0
        ),
        "total_seconds": (end - start).total_seconds(),
        "gaps": gaps,
    }
    return out


async def outage_log(
    session: AsyncSession, start: datetime, end: datetime,
    device_ids: list[int] | None = None, limit: int = 500,
) -> list[dict]:
    """Every down period that overlaps the window, newest first.

    A transition *into* down is paired with the next transition out of it;
    the LEAD window function does that in one pass. A device still down has
    no closing row, which is reported as ongoing rather than as zero.
    """
    scope = "AND c.device_id = ANY(:ids)" if device_ids else ""
    params = {"start": start, "end": end, "lim": limit}
    if device_ids:
        params["ids"] = device_ids

    return await _rows(session, f"""
        WITH paired AS (
          SELECT c.device_id, c.changed_at AS went_down,
                 lead(c.changed_at) OVER (
                   PARTITION BY c.device_id ORDER BY c.changed_at
                 ) AS recovered,
                 c.state
          FROM device_state_changes c
          WHERE c.changed_at <= :end {scope}
        )
        SELECT p.device_id, d.ip_address,
               coalesce(nullif(btrim(d.display_name), ''), nullif(btrim(d.hostname), ''), d.ip_address) AS name,
               p.went_down, p.recovered,
               extract(epoch FROM coalesce(p.recovered, now()) - p.went_down) AS seconds,
               (p.recovered IS NULL) AS ongoing
        FROM paired p JOIN devices d ON d.id = p.device_id
        WHERE p.state = 'down'
          AND coalesce(p.recovered, now()) >= :start
        ORDER BY p.went_down DESC
        LIMIT :lim
    """, **params)


async def estate_availability(
    session: AsyncSession, start: datetime, end: datetime,
    device_ids: list[int] | None = None,
) -> dict:
    """Estate-wide rollup, for the report's availability section.

    `device_ids` scopes it to the devices a filtered report covers. A
    report run over twelve servers that reported the whole estate's
    availability was stating a number about devices it did not contain.
    """
    per_device = await device_availability(session, start, end, device_ids)
    window = per_device.pop("_window")
    measured = [v for v in per_device.values() if v["evidence"]]

    return {
        "window": window,
        "devices_with_evidence": len(measured),
        "devices_without_evidence": len(per_device) - len(measured),
        "mean_availability_pct": (
            round(sum(v["availability_pct"] for v in measured) / len(measured), 3)
            if measured else None
        ),
        "total_outages": sum(v["outages"] for v in measured),
        "total_down_seconds": sum(v["down_seconds"] for v in measured),
        "total_maintenance_seconds": sum(v.get("maintenance_seconds", 0) for v in per_device.values()),
        "fully_available": sum(1 for v in measured if v["down_seconds"] == 0),
    }


# A 32-bit TimeTicks counter holds 2^32 hundredths of a second before it
# wraps back to zero, which is a little over 497 days. A device at or past
# that point reports an uptime that is wrong by a whole cycle, so the
# report flags it rather than printing a figure it cannot stand behind.
TICKS_WRAP_SECONDS = 2 ** 32 / 100.0

# How close to the wrap a reading has to be before it is called out.
WRAP_WARNING_SECONDS = TICKS_WRAP_SECONDS - 14 * 86400


async def reliability(
    session: AsyncSession, start: datetime, end: datetime,
    per_device: dict | None = None, device_ids: list[int] | None = None,
) -> dict:
    """Mean time to failure, to repair, and between failures.

    The three figures an availability audit is normally asked for, and the
    classical formula they feed:

        MTTF  = time spent up        / failures
        MTTR  = time spent recovering / failures repaired
        MTBF  = MTTF + MTTR
        A     = MTTF / MTBF

    Two deliberate choices in how they are counted. A failure is a
    transition *into* down recorded inside the window -- a device that was
    already down when the window opened did not fail during it, and
    counting it would shorten MTBF without anything having happened. And
    MTTR is measured in wall-clock time, because the time taken to restore
    a service does not pause while the poller is restarting; it is the one
    figure here that deliberately does not exclude unobserved time, and an
    outage still open has no repair time at all and is excluded from it.

    The availability this derives is not the same number as the estate
    mean elsewhere in the report: this one weights every device by how
    long it was observed, and the mean weights every device equally. Both
    are reported, because the two answer different questions.
    """
    if per_device is None:
        per_device = await device_availability(session, start, end, device_ids)
    stats = {k: v for k, v in per_device.items() if k != "_window"}
    measured = [v for v in stats.values() if v["evidence"]]

    up = sum(v["up_seconds"] for v in measured)
    down = sum(v["down_seconds"] for v in measured)

    outages = await outage_log(session, start, end, device_ids, limit=100_000)
    pauses = await maintenance_pauses(session, start, end, device_ids)
    failures = [o for o in outages if o["went_down"] > start
                and not any(a <= o["went_down"] < b for a, b in pauses.get(o["device_id"], ()))]
    repaired = [o for o in failures if not o["ongoing"]]
    repair_seconds = sum(float(o["seconds"] or 0) for o in repaired)

    mttf = (up / len(failures)) if failures else None
    mttr = (repair_seconds / len(repaired)) if repaired else None
    mtbf = (mttf + (mttr or 0.0)) if mttf is not None else None
    derived = (
        round(mttf / mtbf * 100, 3)
        if mttf is not None and mtbf else None
    )

    return {
        "devices_measured": len(measured),
        "failures": len(failures),
        "failures_repaired": len(repaired),
        "failures_ongoing": len(failures) - len(repaired),
        "up_seconds": up,
        "down_seconds": down,
        "repair_seconds": repair_seconds,
        "mttf_seconds": mttf,
        "mttr_seconds": mttr,
        "mtbf_seconds": mtbf,
        "availability_pct": derived,
        "longest_repair_seconds": max(
            (float(o["seconds"] or 0) for o in repaired), default=0.0
        ),
        "shortest_repair_seconds": min(
            (float(o["seconds"] or 0) for o in repaired), default=0.0
        ),
    }


async def availability_trend(
    session: AsyncSession, start: datetime, end: datetime,
    max_buckets: int = 30, device_ids: list[int] | None = None,
) -> dict:
    """Availability sliced into equal periods across the window.

    One number for a quarter says nothing about direction, which is the
    question a periodic report exists to answer. Buckets are a day each
    until that would need more than `max_buckets` of them, after which the
    window is divided evenly instead -- a ninety-day report gets thirty
    three-day periods rather than ninety unreadable columns.

    The transition log and the observation gaps are read once and measured
    repeatedly, so the cost is one pass regardless of the bucket count.
    """
    span = (end - start).total_seconds()
    if span <= 0:
        return {"bucket_seconds": 0.0, "buckets": []}

    timelines = await _timelines(session, start, end, device_ids)
    gaps = await observation_gaps(session, start, end)
    pauses = await maintenance_pauses(session, start, end, device_ids)

    count = max(min(max_buckets, int(span // 86400) or 1), 1)
    step = span / count

    buckets = []
    for i in range(count):
        lo = start + timedelta(seconds=step * i)
        hi = end if i == count - 1 else start + timedelta(seconds=step * (i + 1))
        measured = [
            m for m in (_measure(sg, gaps, lo, hi, pauses.get(dev))
                        for dev, sg in timelines.items())
            if m["evidence"]
        ]
        buckets.append({
            "from": lo, "to": hi,
            "devices_with_evidence": len(measured),
            "availability_pct": (
                round(sum(m["availability_pct"] for m in measured) / len(measured), 3)
                if measured else None
            ),
            "down_seconds": sum(m["down_seconds"] for m in measured),
            "outages": sum(m["outages"] for m in measured),
            "unobserved_seconds": sum(
                _overlap(lo, hi, g["from"], g["to"]) for g in gaps
            ),
        })

    return {"bucket_seconds": step, "buckets": buckets}


async def reported_uptime(
    session: AsyncSession, start: datetime, end: datetime,
    device_ids: list[int] | None = None,
) -> dict:
    """What the devices themselves say about how long they have been up.

    A different measurement from everything else in this module, and the
    reason it is worth having: our figures describe what we observed, and
    a host that reboots between two polls is restored before we ever see
    it down. The agent's own counter does not forget, so a reboot shows up
    here as a boot time inside the window with no matching outage.

    hrSystemUptime where the agent implements it and sysUpTime otherwise,
    which the poller has already resolved into the one `uptime` metric.
    Only devices that answer SNMP have it at all.
    """
    scope = "WHERE d.id = ANY(:ids)" if device_ids else ""
    rows = await _rows(session, f"""
        SELECT d.id,
               coalesce(nullif(btrim(d.display_name), ''), nullif(btrim(d.hostname), ''), d.ip_address) AS name,
               d.ip_address,
               u.metric_value AS ticks,
               u.timestamp    AS sampled_at
        FROM devices d
        JOIN LATERAL (
          SELECT m.metric_value, m.timestamp
          FROM metrics m
          WHERE m.device_id = d.id
            AND m.metric_name = 'uptime'
            AND m.timestamp > now() - interval '1 hour'
          ORDER BY m.timestamp DESC
          LIMIT 1
        ) u ON true
        {scope}
    """, **({"ids": device_ids} if device_ids else {}))

    # The denominator is the devices this report covers, not the estate,
    # so "19 of 764" on a twelve-server export cannot happen.
    total = (
        len(device_ids) if device_ids
        else (await _rows(session, "SELECT count(*) AS n FROM devices"))[0]["n"]
    )

    readings, reboots, near_wrap = [], [], 0
    by_device: dict[int, dict] = {}
    for r in rows:
        seconds = float(r["ticks"]) / 100.0
        booted_at = r["sampled_at"] - timedelta(seconds=seconds)
        near = seconds >= WRAP_WARNING_SECONDS
        if near:
            near_wrap += 1
        readings.append(seconds)
        by_device[r["id"]] = {
            "uptime_seconds": seconds,
            "booted_at": booted_at,
            "sampled_at": r["sampled_at"],
            "near_counter_wrap": near,
        }
        if start <= booted_at <= end:
            reboots.append({
                "name": r["name"], "ip": r["ip_address"],
                "booted_at": booted_at, "uptime_seconds": seconds,
            })

    readings.sort()
    median = (
        readings[len(readings) // 2] if len(readings) % 2
        else (readings[len(readings) // 2 - 1] + readings[len(readings) // 2]) / 2
    ) if readings else None

    return {
        # Keyed by device id, for the per-device table. The rollup figures
        # below are derived from the same readings, so the two cannot
        # disagree.
        "by_device": by_device,
        "devices_reporting": len(readings),
        "devices_total": total,
        "devices_not_reporting": total - len(readings),
        "median_uptime_seconds": median,
        "shortest_uptime_seconds": readings[0] if readings else None,
        "longest_uptime_seconds": readings[-1] if readings else None,
        "reboots_in_window": len(reboots),
        # Uncapped on purpose: the PDF trims this for length, the CSV and
        # workbook exports do not, and that difference has to be the
        # renderer's choice rather than baked into the figures.
        "reboots": sorted(reboots, key=lambda b: b["booted_at"], reverse=True),
        "near_counter_wrap": near_wrap,
        "wrap_days": round(TICKS_WRAP_SECONDS / 86400, 1),
    }


def default_window(days: int = 7) -> tuple[datetime, datetime]:
    end = datetime.now(timezone.utc)
    return end - timedelta(days=days), end

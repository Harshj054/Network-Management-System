"""Primary/secondary link SLA (Task 3.3, RFP #21).

Two views of the same history, because they answer different questions:

- **Per link** (for the ISP): how long each circuit was down, whatever the
  other one was doing. This is what an ISP's SLA credits are claimed on.
- **Combined** (internal): how long the site had no working link at all --
  every member down at once. A primary outage covered by the backup is not
  combined downtime.

A member is down when its interface reports down (ifOperStatus down,
notPresent or lowerLayerDown) or when the device carrying it is
unreachable: a dead CE router takes its circuit with it. Dormant counts as
up (a standby link). Time nobody was watching (poller gaps) and maintenance
that stops the SLA clock for the member's device or its interfaces (Task
3.1) are left out, exactly as `availability/service.py` does for devices.

Combined, an instant is
    up        if any member is up
    down      if every member is down
    excluded  otherwise (some member unknown or paused and none up).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select, text

from app.alarms.contract import Severity
from app.sla import alarming
from app.sla.calendar import fmt_duration, period_bounds
from app.sla.interface_state import availability_state

log = logging.getLogger("nms.links")

LINK_COMPONENTS = ("availability", "interfaces")


def _member_name(m, names) -> str:
    who = names.get(m.device_id, f"device #{m.device_id}")
    isp = f" ({m.isp_name})" if m.isp_name else ""
    return f"{who} {m.interface}{isp}"


# ── Timelines ──────────────────────────────────────────────────────────────

async def _device_changes(session, ids, start, end) -> dict[int, list[tuple[datetime, str]]]:
    rows = (await session.execute(text("""
        (SELECT DISTINCT ON (device_id) device_id, state, :start AS at
         FROM device_state_changes WHERE device_id = ANY(:ids) AND changed_at <= :start
         ORDER BY device_id, changed_at DESC)
        UNION ALL
        (SELECT device_id, state, changed_at AS at FROM device_state_changes
         WHERE device_id = ANY(:ids) AND changed_at > :start AND changed_at <= :end)
        ORDER BY device_id, at
    """), {"ids": list(ids), "start": start, "end": end})).all()
    out: dict[int, list] = {}
    for d, state, at in rows:
        out.setdefault(d, []).append((at, state))
    return out


async def _iface_changes(session, members, start, end) -> dict[tuple, list[tuple[datetime, str]]]:
    out: dict[tuple, list] = {}
    for m in members:
        key = (m.device_id, m.interface)
        if key in out:
            continue
        rows = (await session.execute(text("""
            (SELECT state, CAST(:start AS timestamptz) AS at FROM interface_state_changes
             WHERE device_id = :d AND interface = :i AND changed_at <= :start
             ORDER BY changed_at DESC LIMIT 1)
            UNION ALL
            (SELECT state, changed_at AS at FROM interface_state_changes
             WHERE device_id = :d AND interface = :i AND changed_at > :start AND changed_at <= :end)
            ORDER BY at
        """), {"d": m.device_id, "i": m.interface, "start": start, "end": end})).all()
        out[key] = [(at, s) for s, at in rows]
    return out


def _state_at(changes: list[tuple[datetime, str]], t: datetime) -> str | None:
    state = None
    for at, s in changes:
        if at <= t:
            state = s
        else:
            break
    return state


def member_state(dev_state: str | None, iface_state: str | None) -> str:
    if dev_state == "down":
        return "down"
    return availability_state(iface_state)


def _in(spans, t) -> bool:
    return any(a <= t < b for a, b in spans)


def measure(members, dev_changes, if_changes, gaps, pauses, start, end) -> dict:
    """Per-member and combined figures over [start, end].

    `gaps`: [(from, to)] when nobody watched; `pauses`: device -> [(from, to)]
    of maintenance. Walks the union of every change point once.
    """
    points = {start, end}
    for m in members:
        points.update(t for t, _ in dev_changes.get(m.device_id, []) if start < t < end)
        points.update(t for t, _ in if_changes.get((m.device_id, m.interface), []) if start < t < end)
        for a, b in pauses.get(m.device_id, []):
            points.update(t for t in (a, b) if start < t < end)
    for a, b in gaps:
        points.update(t for t in (a, b) if start < t < end)
    points = sorted(points)

    per = {m.id: {"up": 0.0, "down": 0.0, "excluded": 0.0, "maint": 0.0, "outages": [],
                  "_open": None} for m in members}
    comb = {"up": 0.0, "down": 0.0, "excluded": 0.0, "maint": 0.0, "outages": [], "_open": None}

    def track(acc, is_down, a, b):
        if is_down:
            if acc["_open"] is None:
                acc["_open"] = [a, b]
            else:
                acc["_open"][1] = b
        elif acc["_open"] is not None:
            acc["outages"].append(tuple(acc["_open"]))
            acc["_open"] = None

    for a, b in zip(points, points[1:]):
        secs = (b - a).total_seconds()
        if secs <= 0:
            continue
        gap = _in(gaps, a)
        states = []
        paused_any = False
        for m in members:
            if not gap and _in(pauses.get(m.device_id, []), a):
                st = "excluded"
                per[m.id]["maint"] += secs
                paused_any = True
            elif gap:
                st = "excluded"
            else:
                st = member_state(_state_at(dev_changes.get(m.device_id, []), a),
                                  _state_at(if_changes.get((m.device_id, m.interface), []), a))
                if st == "unknown":
                    st = "excluded"
            states.append(st)
            acc = per[m.id]
            acc[st] += secs
            if st != "excluded":
                track(acc, st == "down", a, b)
        if any(s == "up" for s in states):
            c = "up"
        elif states and all(s == "down" for s in states):
            c = "down"
        else:
            c = "excluded"
        comb[c] += secs
        if c == "excluded" and paused_any:
            comb["maint"] += secs
        if c != "excluded":
            track(comb, c == "down", a, b)

    def finish(acc):
        if acc["_open"] is not None:
            acc["outages"].append(tuple(acc["_open"]))
        measured = acc["up"] + acc["down"]
        outages = acc["outages"]
        return {
            "up_seconds": acc["up"], "down_seconds": acc["down"],
            "excluded_seconds": acc["excluded"], "maintenance_seconds": acc["maint"],
            "measured_seconds": measured,
            "availability_pct": round(acc["up"] / measured * 100, 3) if measured else None,
            "outages": len(outages),
            "longest_outage_seconds": max(((b - a).total_seconds() for a, b in outages), default=0.0),
            "outage_log": [{"from": a, "to": b, "seconds": (b - a).total_seconds(),
                            "ongoing": b >= end} for a, b in outages],
        }

    return {"members": {mid: finish(acc) for mid, acc in per.items()},
            "combined": finish(comb)}


async def group_figures(session, group, start: datetime, end: datetime) -> dict:
    """Combined and per-link figures for one link group over [start, end]."""
    from app.availability.service import observation_gaps
    from app.maintenance.service import sla_pauses
    members = list(group.members)
    if not members or end <= start:
        return {"combined": None, "members": {}}
    ids = {m.device_id for m in members}
    dev = await _device_changes(session, ids, start, end)
    ifc = await _iface_changes(session, members, start, end)
    gaps = [(g["from"], g["to"]) for g in await observation_gaps(session, start, end)]
    pauses = await sla_pauses(session, start, end, ids, components=LINK_COMPONENTS)
    return measure(members, dev, ifc, gaps, pauses, start, end)


async def current_states(session, members) -> dict[int, tuple[str, datetime | None]]:
    """member id -> (up | down | unknown, since)."""
    from app.models.device import Device
    out = {}
    ids = {m.device_id for m in members}
    devs = {d.id: d for d in (await session.execute(
        select(Device).where(Device.id.in_(ids)))).scalars().all()} if ids else {}
    for m in members:
        row = (await session.execute(text("""
            SELECT state, changed_at FROM interface_state_changes
            WHERE device_id = :d AND interface = :i ORDER BY changed_at DESC LIMIT 1
        """), {"d": m.device_id, "i": m.interface})).first()
        d = devs.get(m.device_id)
        st = member_state(d.status if d else None, row[0] if row else None)
        since = row[1] if row else None
        if d is not None and d.status == "down":
            since = getattr(d, "state_since", None) or since
        out[m.id] = (st, since)
    return out


def group_state(states: list[str]) -> str:
    if states and all(s == "down" for s in states):
        return "down"
    if any(s == "down" for s in states):
        return "degraded"
    if states and all(s == "up" for s in states):
        return "up"
    return "unknown"


# ── Alarms ─────────────────────────────────────────────────────────────────

async def reconcile_all_down(redis=None, now: datetime | None = None) -> dict:
    """Raise "all links down" for a group with every member down, clear it
    when one comes back. Run by the poller every 30 s."""
    from app.core.database import AsyncSessionLocal
    from app.models.device import Device
    from app.models.sla import LinkGroup
    now = now or datetime.now(timezone.utc)
    wanted = []
    async with AsyncSessionLocal() as session:
        groups = (await session.execute(select(LinkGroup).where(
            LinkGroup.enabled.is_(True), LinkGroup.alarm_all_down.is_(True)))).scalars().all()
        labels = {d.id: d.label for d in (await session.execute(select(Device))).scalars().all()}
        for g in groups:
            members = list(g.members)
            if len(members) < 2:
                continue
            states = await current_states(session, members)
            st = group_state([s for s, _ in states.values()])
            primary = next((m for m in members if m.role == "primary"), members[0])
            where = g.site or g.name
            down_names = ", ".join(_member_name(m, labels) for m in members)
            wanted.append(alarming.Wanted(
                device_id=primary.device_id, rule_ref=f"link:{g.id}", labels={"link": "all"},
                severity=Severity.parse(g.down_severity) if st == "down" else None,
                message=f"All links down at {where}: {down_names}",
                clear_message=f"Connectivity restored at {where}",
                state=st, kind="link", ref_id=g.id, target="all"))
        open_now = await alarming.open_alarms(session, "link")
    return await alarming.sync(
        "link", wanted, open_now, now, redis=redis, owned=lambda k: _rule_kind(k) == "link",
        stale_message="Link group removed or alarm turned off")


async def evaluate_sla(redis=None, now: datetime | None = None) -> dict:
    """Period-to-date ISP (per link) and combined SLA standings; breach and
    early-warning alarms through K1. Run with the SLA evaluator."""
    from app.core.database import AsyncSessionLocal
    from app.models.device import Device
    from app.models.sla import LinkGroup
    from app.sla.service import judge
    now = now or datetime.now(timezone.utc)
    wanted = []
    stats = {"groups": 0}
    async with AsyncSessionLocal() as session:
        groups = (await session.execute(select(LinkGroup).where(
            LinkGroup.enabled.is_(True)))).scalars().all()
        labels = {d.id: d.label for d in (await session.execute(select(Device))).scalars().all()}
        for g in groups:
            ps, pe = period_bounds(g.period, now)
            try:
                fig = await group_figures(session, g, ps, min(now, pe))
            except Exception:
                log.exception("link group %s evaluation failed", g.id)
                continue
            stats["groups"] += 1
            total = (pe - ps).total_seconds()
            where = g.site or g.name
            checks = []
            if g.combined_target_pct is not None and fig.get("combined"):
                checks.append(("combined", g.combined_target_pct, fig["combined"],
                               f"Combined link SLA at {where}", g.members[0].device_id if g.members else None))
            for m in g.members:
                if m.target_pct is not None and m.id in fig["members"]:
                    checks.append((str(m.id), m.target_pct, fig["members"][m.id],
                                   f"ISP SLA {m.isp_name or ''} {m.circuit_id or ''}".strip()
                                   + f" on {_member_name(m, labels)}", m.device_id))
            for key, target, f, what, dev in checks:
                # The allowance is over the whole period less maintenance
                # (as for device SLAs); poller gaps are not held against it.
                budget = max((1 - target / 100) * (total - f["maintenance_seconds"]), 0.0)
                state, used = judge(f["down_seconds"], budget, f["measured_seconds"], 80)
                sev = None
                if state == "breached":
                    sev = Severity.MAJOR
                elif state == "warning":
                    sev = Severity.WARNING
                if state == "breached":
                    msg = (f"{what} breached: {f['availability_pct']:.3f}% (target {target:g}%), "
                           f"down {fmt_duration(f['down_seconds'])} of "
                           f"{fmt_duration(budget)} allowed")
                else:
                    msg = (f"{what} at risk: {used or 0:.0f}% of the downtime allowance used "
                           f"({fmt_duration(budget - f['down_seconds'])} left)")
                wanted.append(alarming.Wanted(
                    device_id=dev, rule_ref=f"linksla:{g.id}", labels={"member": key},
                    severity=sev, message=msg, clear_message=f"{what} back within target",
                    value=f["availability_pct"], state=state, kind="link", ref_id=g.id,
                    target=key))
        open_now = await alarming.open_alarms(session, "link")
    res = await alarming.sync("link", wanted, open_now, now, redis=redis,
                              owned=lambda k: _rule_kind(k) == "linksla",
                              stale_message="Link SLA no longer applies")
    stats.update(res)
    return stats


def _rule_kind(key: str) -> str:
    """link:<dev>:<kind>:<group>:<hash> -> kind (link | linksla)."""
    parts = key.split(":")
    return parts[2] if len(parts) > 2 else ""

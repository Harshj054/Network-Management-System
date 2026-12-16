"""Rule engine evaluator (Task 4.1, RFP #12 a–g).

Each enabled rule runs every `evaluate_every_s`:

1. Scope (a): the devices of the group, branch, node, critical set or the
   estate — or the member circuits of an aggregation link — narrowed by the
   device-field filter (b).
2. Measure (c, d): per object, the min / max / avg / last of a metric over
   the window (raw samples up to 6 h, 5-minute rollups beyond), or the
   number of open alarms matching the condition. `combine` folds every
   object into one figure (the aggregation link as one pipe).
3. Count (e): the result is appended to the object's last-M history; the
   rule fires at N hits in the last M and clears below N. The history is
   kept in `rule_states`, so a restart neither loses nor repeats a count.
4. Raise / clear through K1 (source "engine", rule_ref "rule:<id>") with the
   rule's own messages (f) and its severity mapped error → Major,
   warning → Warning, info → Info (g). Info is never an alarm in K1, so an
   info rule shows only on its own page and on the K4 feed.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, text

from app.alarms.contract import AlarmEvent, Severity, clear_alarm, label_hash, raise_alarm
from app.core import realtime
from app.rules import condition as C

log = logging.getLogger("nms.rules")

RAW_MAX_WINDOW_S = 6 * 3600
SOURCE = "engine"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Obj:
    key: str
    device_id: int | None
    labels: dict
    value: float | None
    samples: int = 0
    detail: dict = field(default_factory=dict)


@dataclass
class Target:
    """What a rule covers right now."""
    devices: dict                                   # id -> Device
    members: list = field(default_factory=list)     # [(device_id, interface)] for link_group
    group_name: str | None = None


def rule_ref(rule_id: int) -> str:
    return f"rule:{rule_id}"


async def resolve_target(session, rule) -> Target:
    from app.alarms.pipeline import _load_scopes
    from app.models.device import Device
    filters = rule.device_filter or []
    q = select(Device).where(Device.is_hidden.isnot(True))
    members: list = []
    group_name = None
    if rule.scope_type == "device":
        q = q.where(Device.id == rule.scope_id)
    elif rule.scope_type == "critical":
        q = q.where(Device.is_critical.is_(True))
    elif rule.scope_type == "link_group":
        from app.models.sla import LinkGroup, LinkGroupMember
        g = await session.get(LinkGroup, rule.scope_id)
        group_name = g.name if g else None
        members = [(d, i) for d, i in (await session.execute(
            select(LinkGroupMember.device_id, LinkGroupMember.interface).where(
                LinkGroupMember.link_group_id == rule.scope_id))).all()]
        q = q.where(Device.id.in_({d for d, _ in members} or {-1}))
    devices = {d.id: d for d in (await session.execute(q)).scalars().all()}
    if rule.scope_type in ("group", "branch"):
        scopes = await _load_scopes(session)
        keep = set()
        for dev, sc in scopes.items():
            if (rule.scope_type == "group" and sc.group_id == rule.scope_id) or (
                    rule.scope_type == "branch" and rule.scope_id in sc.branch_chain):
                keep.add(dev)
        devices = {k: v for k, v in devices.items() if k in keep}
    devices = {k: v for k, v in devices.items() if C.device_matches(v, filters)}
    if members:
        members = [(d, i) for d, i in members if d in devices]
    return Target(devices=devices, members=members, group_name=group_name)


async def measure_metric(session, cond: dict, target: Target, at: datetime) -> list[Obj]:
    ids = sorted(target.devices)
    if not ids:
        return []
    since = at - timedelta(seconds=cond["window_s"])
    params = {"m": cond["metric"], "since": since, "at": at, "ids": ids}
    if cond["window_s"] <= RAW_MAX_WINDOW_S:
        sql = """
            SELECT device_id, label_hash,
                   (array_agg(labels ORDER BY timestamp DESC))[1] AS labels,
                   min(metric_value) AS vmin, max(metric_value) AS vmax,
                   avg(metric_value) AS vavg,
                   (array_agg(metric_value ORDER BY timestamp DESC))[1] AS vlast,
                   count(*) AS n
            FROM metrics
            WHERE metric_name = :m AND timestamp > :since AND timestamp <= :at
              AND device_id = ANY(:ids)
            GROUP BY device_id, label_hash"""
    else:
        sql = """
            SELECT device_id, label_hash,
                   (array_agg(labels ORDER BY bucket DESC))[1] AS labels,
                   min(min) AS vmin, max(max) AS vmax,
                   sum(avg * samples) / NULLIF(sum(samples), 0) AS vavg,
                   (array_agg(last ORDER BY last_at DESC))[1] AS vlast,
                   sum(samples) AS n
            FROM metric_rollups_5m
            WHERE metric_name = :m AND bucket >= :since AND bucket <= :at
              AND device_id = ANY(:ids)
            GROUP BY device_id, label_hash"""
    rows = (await session.execute(text(sql), params)).mappings().all()
    agg = {"min": "vmin", "max": "vmax", "avg": "vavg", "last": "vlast"}[cond["aggregate"]]
    member_set = {(d, i) for d, i in target.members}
    out = []
    for r in rows:
        labels = dict(r["labels"] or {})
        if not C.labels_match(cond.get("objects") or {}, labels):
            continue
        if target.members and (r["device_id"], labels.get("interface")) not in member_set:
            continue
        v = r[agg]
        out.append(Obj(key=f"{r['device_id']}:{r['label_hash']}", device_id=r["device_id"],
                       labels=labels, value=None if v is None else float(v),
                       samples=int(r["n"] or 0)))
    return out


async def measure_alarms(session, cond: dict, target: Target) -> list[Obj]:
    from app.models.active_alert import ActiveAlert
    ids = sorted(target.devices)
    if not ids:
        return []
    q = select(ActiveAlert.device_id, ActiveAlert.severity, ActiveAlert.metric_name).where(
        ActiveAlert.resolved_at.is_(None), ActiveAlert.suppressed_by.is_(None),
        ActiveAlert.device_id.in_(ids), ActiveAlert.source.in_(cond["sources"]))
    if cond.get("metrics"):
        q = q.where(ActiveAlert.metric_name.in_(cond["metrics"]))
    floor = Severity(cond["min_severity"]).rank if cond.get("min_severity") else None
    counts = {d: 0 for d in ids}
    for dev, sev, _m in (await session.execute(q)).all():
        try:
            rank = Severity.parse(sev).rank
        except ValueError:
            continue
        if floor is None or rank >= floor:
            counts[dev] += 1
    return [Obj(key=f"{d}:", device_id=d, labels={}, value=float(n), samples=1)
            for d, n in counts.items()]


def combine(cond: dict, rule, target: Target, objs: list[Obj]) -> list[Obj]:
    how = cond.get("combine", "each") if cond["kind"] == "metric" else "each"
    if how == "each":
        return objs
    vals = [o.value for o in objs if o.value is not None]
    if rule.scope_type == "link_group":
        labels = {"link_group": str(rule.scope_id)}
    else:
        labels = {"scope": f"{rule.scope_type}:{rule.scope_id or '*'}"}
    if not vals:
        return []
    v = {"sum": sum(vals), "avg": sum(vals) / len(vals), "min": min(vals),
         "max": max(vals)}[how]
    return [Obj(key="combined", device_id=None, labels=labels, value=v,
                samples=sum(o.samples for o in objs), detail={"objects": len(vals)})]


async def measure(session, rule, cond: dict, at: datetime) -> tuple[Target, list[Obj]]:
    target = await resolve_target(session, rule)
    if cond["kind"] == "metric":
        objs = await measure_metric(session, cond, target, at)
    else:
        objs = await measure_alarms(session, cond, target)
    return target, combine(cond, rule, target, objs)


def _object_text(labels: dict) -> str:
    vals = [str(v) for k, v in labels.items() if k not in ("type",)]
    return f" {'/'.join(vals)}" if vals else ""


def context(rule, cond, target: Target, obj: Obj, hits: int) -> dict:
    dev = target.devices.get(obj.device_id) if obj.device_id is not None else None
    if dev is not None:
        name = dev.display_name or dev.hostname or dev.ip_address
    elif rule.scope_type == "link_group":
        name = f"link group {target.group_name or rule.scope_id}"
    else:
        name = "scope"
    return {
        "rule": rule.name, "device": name, "ip": dev.ip_address if dev else "",
        "object": _object_text(obj.labels) if obj.labels.get("link_group") is None else "",
        "metric": cond.get("metric") or "alarms", "aggregate": cond.get("aggregate", "count"),
        "value": obj.value, "threshold": cond["value"], "op": cond["op"],
        "window": f"{cond.get('window_s', 0) // 60} min", "hits": hits,
        "of": rule.repeat_m, "severity": rule.severity, "condition": C.describe(cond),
    }


async def evaluate_rule(session, rule, *, at: datetime | None = None, redis=None) -> dict:
    """One evaluation. The caller commits."""
    from app.models.rule_engine import RuleState
    at = at or utcnow()
    cond = C.validate(rule.condition)
    target, objs = await measure(session, rule, cond, at)
    severity = C.SEVERITY_MAP[rule.severity]
    states = {s.object_key: s for s in (await session.execute(
        select(RuleState).where(RuleState.rule_id == rule.id))).scalars().all()}
    stats = {"objects": len(objs), "firing": 0, "raised": 0, "cleared": 0}
    seen = set()
    for obj in objs:
        seen.add(obj.key)
        hit = C.compare(cond, obj.value)
        st = states.get(obj.key)
        if st is None:
            st = RuleState(rule_id=rule.id, object_key=obj.key, device_id=obj.device_id,
                           history="", firing=False)
            session.add(st)
        hist = (st.history + ("1" if hit else "0"))[-rule.repeat_m:]
        hits = hist.count("1")
        fire = hits >= rule.repeat_n
        ev = AlarmEvent(source=SOURCE, device_id=obj.device_id, severity=severity,
                        message="", at=at, rule_ref=rule_ref(rule.id), labels=obj.labels,
                        metric_name=cond.get("metric"), value=obj.value)
        ctx = context(rule, cond, target, obj, hits)
        if fire and not st.firing:
            msg = C.render(rule.raise_message, ctx, C.DEFAULT_RAISE)
            if severity.is_alarm:
                await raise_alarm(replace(ev, message=msg), redis=redis)
            stats["raised"] += 1
            await realtime.publish(redis, realtime.RuleEvent(
                engine="rule", ref_id=rule.id, device_id=obj.device_id, state="firing",
                labels=obj.labels, value=obj.value, severity=severity.value))
        elif st.firing and not fire:
            msg = C.render(rule.clear_message, ctx, C.DEFAULT_CLEAR)
            if severity.is_alarm:
                await clear_alarm(ev.dedup_key, at, msg, redis=redis)
            stats["cleared"] += 1
            await realtime.publish(redis, realtime.RuleEvent(
                engine="rule", ref_id=rule.id, device_id=obj.device_id, state="cleared",
                labels=obj.labels, value=obj.value, severity=severity.value))
        st.history, st.firing, st.updated_at = hist, fire, at
        st.last_value = {"value": obj.value, "labels": obj.labels, "samples": obj.samples,
                         "dedup_key": ev.dedup_key, "hit": hit}
        stats["firing"] += int(fire)
    # Objects that left the scope (device removed, filter changed): clear and forget.
    # Objects still in scope but with no data this time keep their count.
    for key, st in states.items():
        if key in seen:
            continue
        in_scope = (st.device_id in target.devices) if st.device_id is not None else bool(objs)
        if in_scope and cond["kind"] == "metric":
            continue
        if st.firing and st.last_value and st.last_value.get("dedup_key"):
            await clear_alarm(st.last_value["dedup_key"], at, "No longer in the rule's scope",
                              redis=redis)
            stats["cleared"] += 1
        await session.delete(st)
    rule.last_run_at = at
    rule.last_run_status = (f"ok: {stats['objects']} object(s), {stats['firing']} firing")[:200]
    return stats


async def retire(session, rule_id: int, at: datetime | None = None, *, redis=None,
                 message: str = "Rule disabled or deleted") -> int:
    """Clear every alarm a rule holds open and forget its counts."""
    from app.models.active_alert import ActiveAlert
    from app.models.rule_engine import RuleState
    at = at or utcnow()
    keys = (await session.execute(select(ActiveAlert.dedup_key).where(
        ActiveAlert.source == SOURCE, ActiveAlert.resolved_at.is_(None),
        ActiveAlert.dedup_key.like(f"{SOURCE}:%:{rule_ref(rule_id)}:%")))).scalars().all()
    for k in keys:
        await clear_alarm(k, at, message, redis=redis)
    await session.execute(delete(RuleState).where(RuleState.rule_id == rule_id))
    return len(keys)


async def run_due(*, redis=None, at: datetime | None = None, only: int | None = None) -> dict:
    """Evaluate every enabled rule that is due (or just `only`)."""
    from app.core.database import AsyncSessionLocal
    from app.models.rule_engine import Rule
    at = at or utcnow()
    totals = {"rules": 0, "raised": 0, "cleared": 0, "failed": 0}
    async with AsyncSessionLocal() as session:
        q = select(Rule.id, Rule.last_run_at, Rule.evaluate_every_s).where(Rule.enabled.is_(True))
        if only is not None:
            q = select(Rule.id, Rule.last_run_at, Rule.evaluate_every_s).where(Rule.id == only)
        due = [rid for rid, last, every in (await session.execute(q)).all()
               if only is not None or last is None
               or (at - last).total_seconds() >= every - 5]
    for rid in due:
        async with AsyncSessionLocal() as session:
            rule = await session.get(Rule, rid)
            if rule is None:
                continue
            try:
                stats = await evaluate_rule(session, rule, at=at, redis=redis)
                await session.commit()
                totals["rules"] += 1
                totals["raised"] += stats["raised"]
                totals["cleared"] += stats["cleared"]
            except Exception as e:
                await session.rollback()
                log.exception("rule %s failed", rid)
                totals["failed"] += 1
                async with AsyncSessionLocal() as s2:
                    r = await s2.get(Rule, rid)
                    if r is not None:
                        r.last_run_at = at
                        r.last_run_status = f"error: {e}"[:200]
                        await s2.commit()
    return totals


async def preview(session, rule, *, at: datetime | None = None, limit: int = 200) -> dict:
    """Which devices and objects a (possibly unsaved) rule matches, and which
    breach right now. Writes nothing."""
    at = at or utcnow()
    cond = C.validate(rule.condition)
    target, objs = await measure(session, rule, cond, at)
    rows = []
    for o in sorted(objs, key=lambda o: (not C.compare(cond, o.value), o.key))[:limit]:
        dev = target.devices.get(o.device_id) if o.device_id is not None else None
        rows.append({"device_id": o.device_id,
                     "device": (dev.display_name or dev.hostname or dev.ip_address) if dev
                     else None,
                     "ip_address": dev.ip_address if dev else None,
                     "labels": o.labels, "value": o.value, "samples": o.samples,
                     "breach": C.compare(cond, o.value)})
    devs = sorted(target.devices.values(), key=lambda d: d.ip_address or "")
    return {
        "condition": C.describe(cond),
        "severity": C.SEVERITY_MAP[rule.severity].value,
        "device_count": len(devs),
        "devices": [{"id": d.id, "name": d.display_name or d.hostname or d.ip_address,
                     "ip_address": d.ip_address, "vendor": d.vendor,
                     "device_type": d.device_type, "location": d.location}
                    for d in devs[:limit]],
        "members": [{"device_id": d, "interface": i} for d, i in target.members],
        "object_count": len(objs),
        "breaching": sum(1 for o in objs if C.compare(cond, o.value)),
        "objects": rows,
    }


__all__ = ["evaluate_rule", "run_due", "preview", "retire", "label_hash"]

"""SLA targets: compliance, error budget and breach alarms (Task 3.2, RFP #6).

Availability comes from the same transition log and measuring rules as the
availability reports (`availability/service.py`): unobserved time, the
maintenance windows that stop the SLA clock (Task 3.1) and, for a
business-hours SLA, the hours outside the calendar are left out of both
sides. Suppressed alarms play no part: these figures are measured from
reachability and metrics, never from alarm rows (decision 20).

The error budget is what the target allows over the whole period:

    budget = (1 - target) x (period seconds in the calendar - maintenance)

Scheduled maintenance later in the period is already known (occurrences
are materialised ahead), so the budget does not shrink when a window starts.
A standing is

    breached   more downtime than the budget: the period can no longer meet it
    warning    `warning_budget_pct` of the budget or more is used
    ok         otherwise
    no_data    nothing observed yet this period

Performance targets ("ping RTT <= 50 ms in 95 % of intervals") count the
5-minute intervals of the period that met the target, worst object first
for per-interface or per-disk metrics; their budget is the share of
intervals allowed to miss.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace

from sqlalchemy import delete, select, text

from app.alarms.contract import Severity
from app.sla import alarming
from app.sla.calendar import (
    business_spans, clip, complement, fmt_duration, period_bounds, previous_period, seconds,
)

log = logging.getLogger("nms.sla")

BUCKET_SECONDS = 300
PERIOD_WORD = {"week": "week", "month": "month", "quarter": "quarter"}


@dataclass
class Standing:
    sla_id: int
    device_id: int | None
    target: str
    period_start: datetime
    period_end: datetime
    target_pct: float
    compliance_pct: float | None
    measured_seconds: float
    bad_seconds: float
    excluded_seconds: float
    budget_seconds: float
    budget_remaining_seconds: float
    budget_used_pct: float | None
    state: str
    detail: dict = field(default_factory=dict)

    def row(self, evaluated_at: datetime) -> dict:
        d = dict(self.__dict__)
        d["detail"] = json.loads(json.dumps(self.detail, default=str))
        d["evaluated_at"] = evaluated_at
        return d


def judge(bad: float, budget: float, measured: float, warning_pct: float) -> tuple[str, float | None]:
    if measured <= 0:
        return "no_data", None
    if budget <= 0:
        used = 100.0 if bad > 0 else 0.0
    else:
        used = bad / budget * 100
    if bad > budget:
        return "breached", round(used, 2)
    if used >= warning_pct:
        return "warning", round(used, 2)
    return "ok", round(used, 2)


def scope_devices(defn, scopes: dict) -> list[int]:
    out = []
    for dev, sc in scopes.items():
        t = defn.scope_type
        if (t == "all" or (t == "critical" and sc.is_critical)
                or (t == "device" and dev == defn.scope_id)
                or (t == "group" and sc.group_id == defn.scope_id)
                or (t == "branch" and defn.scope_id in sc.branch_chain)):
            out.append(dev)
    return sorted(out)


def calendar_off(defn, start: datetime, end: datetime):
    """Spans outside the SLA calendar (nothing for 24x7)."""
    if defn.calendar != "business":
        return []
    return complement(business_spans(start, end, defn.business_days, defn.business_start,
                                     defn.business_end), start, end)


async def _availability(session, defn, ids, ps, pe, hi, off, pauses) -> list[Standing]:
    from app.availability.service import _measure, _timelines, observation_gaps
    from app.maintenance.service import merge
    timelines = await _timelines(session, ps, hi, ids)
    gaps = await observation_gaps(session, ps, hi)
    target = defn.availability_target_pct
    out = []
    for dev in ids:
        maint = pauses.get(dev, [])
        full_excluded = merge(list(off) + list(maint))
        schedulable = (pe - ps).total_seconds() - seconds(full_excluded)
        budget = max((1 - target / 100.0) * schedulable, 0.0)
        paused_so_far = merge(clip(off, ps, hi) + clip(maint, ps, hi))
        m = _measure(timelines.get(dev, []), gaps, ps, hi, paused_so_far)
        bad = m["down_seconds"]
        state, used = judge(bad, budget, m["observed_seconds"], defn.warning_budget_pct)
        out.append(Standing(
            sla_id=defn.id, device_id=dev, target="availability", period_start=ps,
            period_end=pe, target_pct=target, compliance_pct=m["availability_pct"],
            measured_seconds=m["observed_seconds"], bad_seconds=bad,
            excluded_seconds=seconds(clip(maint, ps, hi)), budget_seconds=budget,
            budget_remaining_seconds=budget - bad, budget_used_pct=used, state=state,
            detail={"outages": m["outages"],
                    "longest_outage_seconds": m["longest_outage_seconds"],
                    "schedulable_seconds": schedulable}))
    return out


_PERF_SQL = """
WITH ex AS (
  SELECT * FROM jsonb_to_recordset(CAST(:ex AS jsonb)) AS x(d int, f timestamptz, t timestamptz)
), b AS (
  SELECT r.device_id, r.bucket, {agg}(r.avg) AS v
  FROM metric_rollups_5m r
  WHERE r.metric_name = :metric AND r.bucket >= :s AND r.bucket < :e
    AND r.device_id = ANY(:ids)
    {calendar}
    AND NOT EXISTS (SELECT 1 FROM ex WHERE ex.d = r.device_id
                    AND r.bucket >= ex.f AND r.bucket < ex.t)
  GROUP BY r.device_id, r.bucket
)
SELECT device_id, count(*) AS total,
       count(*) FILTER (WHERE NOT (v {cmp} :target)) AS bad,
       avg(v) AS mean, max(v) AS worst_max, min(v) AS worst_min
FROM b GROUP BY device_id
"""

_CALENDAR_SQL = """
    AND (extract(isodow FROM r.bucket AT TIME ZONE 'Asia/Kolkata')::int - 1) = ANY(:days)
    AND (r.bucket AT TIME ZONE 'Asia/Kolkata')::time >= :open_t
    AND (r.bucket AT TIME ZONE 'Asia/Kolkata')::time < :close_t
"""


async def _performance(session, defn, t, ids, ps, pe, hi, off, pauses) -> list[Standing]:
    from app.maintenance.service import merge
    cmp = "<=" if t.comparator == "<=" else ">="
    agg = "max" if cmp == "<=" else "min"            # worst object of the device
    ex = [{"d": d, "f": s.isoformat(), "t": e.isoformat()}
          for d, spans in pauses.items() for s, e in spans]
    params = {"metric": t.metric_name, "s": ps, "e": hi, "ids": ids, "target": t.target_value,
              "ex": json.dumps(ex)}
    cal = ""
    if defn.calendar == "business":
        cal = _CALENDAR_SQL
        params.update(days=list(defn.business_days), open_t=defn.business_start,
                      close_t=defn.business_end)
    rows = {r["device_id"]: r for r in (await session.execute(
        text(_PERF_SQL.format(agg=agg, cmp=cmp, calendar=cal)), params)).mappings()}
    out = []
    for dev in ids:
        r = rows.get(dev)
        total = int(r["total"]) if r else 0
        bad_n = int(r["bad"]) if r else 0
        maint = pauses.get(dev, [])
        schedulable = (pe - ps).total_seconds() - seconds(merge(list(off) + list(maint)))
        budget = max((1 - t.required_pct / 100.0) * schedulable, 0.0)
        bad = bad_n * BUCKET_SECONDS
        measured = total * BUCKET_SECONDS
        state, used = judge(bad, budget, measured, defn.warning_budget_pct)
        out.append(Standing(
            sla_id=defn.id, device_id=dev, target=t.metric_name, period_start=ps, period_end=pe,
            target_pct=t.required_pct,
            compliance_pct=round((total - bad_n) / total * 100, 3) if total else None,
            measured_seconds=measured, bad_seconds=bad,
            excluded_seconds=seconds(clip(maint, ps, hi)), budget_seconds=budget,
            budget_remaining_seconds=budget - bad, budget_used_pct=used, state=state,
            detail={"comparator": t.comparator, "target_value": t.target_value,
                    "intervals": total, "intervals_missed": bad_n,
                    "mean": float(r["mean"]) if r and r["mean"] is not None else None,
                    "worst": (float(r["worst_max"] if cmp == "<=" else r["worst_min"])
                              if r and r["worst_max"] is not None else None)}))
    return out


def summarise(defn, standings: list[Standing], target: str, ps, pe) -> Standing:
    mine = [s for s in standings if s.target == target and s.device_id is not None]
    measured = [s for s in mine if s.state != "no_data"]
    counts = {k: sum(1 for s in mine if s.state == k) for k in ("ok", "warning", "breached",
                                                               "no_data")}
    worst = ("breached" if counts["breached"] else "warning" if counts["warning"]
             else "ok" if measured else "no_data")
    return Standing(
        sla_id=defn.id, device_id=None, target=target, period_start=ps, period_end=pe,
        target_pct=mine[0].target_pct if mine else 0.0,
        compliance_pct=(round(sum(s.compliance_pct for s in measured) / len(measured), 3)
                        if measured else None),
        measured_seconds=sum(s.measured_seconds for s in mine),
        bad_seconds=sum(s.bad_seconds for s in mine),
        excluded_seconds=sum(s.excluded_seconds for s in mine),
        budget_seconds=sum(s.budget_seconds for s in mine),
        budget_remaining_seconds=sum(s.budget_remaining_seconds for s in mine),
        budget_used_pct=max((s.budget_used_pct for s in measured
                             if s.budget_used_pct is not None), default=None),
        state=worst, detail={"devices": len(mine), **counts})


async def evaluate_definition(session, defn, scopes: dict, period: tuple[datetime, datetime],
                              now: datetime) -> list[Standing]:
    from app.maintenance.service import sla_pauses
    ps, pe = period
    hi = min(now, pe)
    ids = scope_devices(defn, scopes)
    if not ids or hi <= ps:
        return []
    pauses = await sla_pauses(session, ps, pe, ids)
    off = calendar_off(defn, ps, pe)
    out: list[Standing] = []
    if defn.availability_target_pct is not None:
        out += await _availability(session, defn, ids, ps, pe, hi, off, pauses)
    for t in defn.targets:
        out += await _performance(session, defn, t, ids, ps, pe, hi, off, pauses)
    for target in {s.target for s in out}:
        out.append(summarise(defn, out, target, ps, pe))
    return out


async def store(session, defn_id: int, period_start: datetime, standings: list[Standing],
                now: datetime) -> None:
    from app.models.sla import SlaStatus
    await session.execute(delete(SlaStatus).where(SlaStatus.sla_id == defn_id,
                                                  SlaStatus.period_start == period_start))
    if standings:
        await session.execute(SlaStatus.__table__.insert(), [s.row(now) for s in standings])


# ── Alarms ─────────────────────────────────────────────────────────────────

def _target_label(target: str) -> str:
    if target == "availability":
        return "availability"
    from app.alarms.catalog import CATALOG
    entry = CATALOG.get(target)
    return entry.label if entry else target


def wanted_alarms(defn, standings: list[Standing], names: dict[int, str]) -> list[alarming.Wanted]:
    out = []
    word = PERIOD_WORD.get(defn.period, "period")
    for s in standings:
        if s.device_id is None:
            continue
        dev = names.get(s.device_id, f"device #{s.device_id}")
        label = _target_label(s.target)
        sev = None
        if defn.alarms_enabled and defn.enabled:
            if s.state == "breached":
                sev = Severity.parse(defn.breach_severity)
            elif s.state == "warning":
                sev = Severity.WARNING
        if s.target == "availability":
            if s.state == "breached":
                msg = (f"SLA breached — {defn.name}: {dev} availability "
                       f"{s.compliance_pct:.3f}% (target {s.target_pct:g}%), down "
                       f"{fmt_duration(s.bad_seconds)} of {fmt_duration(s.budget_seconds)} "
                       f"allowed this {word}")
            else:
                msg = (f"SLA at risk — {defn.name}: {dev} has used {s.budget_used_pct or 0:.0f}% "
                       f"of its downtime budget ({fmt_duration(s.budget_remaining_seconds)} "
                       f"left this {word})")
        else:
            d = s.detail
            goal = f"{label} {d.get('comparator')} {d.get('target_value'):g}"
            if s.state == "breached":
                msg = (f"SLA breached — {defn.name}: {dev} met “{goal}” in "
                       f"{s.compliance_pct or 0:.1f}% of intervals (needs {s.target_pct:g}%)")
            else:
                msg = (f"SLA at risk — {defn.name}: {dev} has used {s.budget_used_pct or 0:.0f}% "
                       f"of the intervals allowed to miss “{goal}” this {word}")
        out.append(alarming.Wanted(
            device_id=s.device_id, rule_ref=f"sla:{defn.id}", labels={"target": s.target},
            severity=sev, message=msg,
            clear_message=f"{defn.name}: {dev} {label} back within its SLA",
            metric_name=None if s.target == "availability" else s.target,
            value=s.compliance_pct, state=s.state, kind="sla", ref_id=defn.id, target=s.target))
    return out


# ── The run ────────────────────────────────────────────────────────────────

_DEF_FIELDS = ("id", "name", "enabled", "scope_type", "scope_id", "period", "calendar",
               "business_days", "business_start", "business_end", "availability_target_pct",
               "warning_budget_pct", "alarms_enabled", "breach_severity", "created_at")
_TARGET_FIELDS = ("id", "metric_name", "comparator", "target_value", "required_pct")


def snapshot(defn) -> SimpleNamespace:
    ns = SimpleNamespace(**{f: getattr(defn, f) for f in _DEF_FIELDS})
    ns.targets = [SimpleNamespace(**{f: getattr(t, f) for f in _TARGET_FIELDS})
                  for t in defn.targets]
    return ns


async def evaluate_all(session_factory=None, now: datetime | None = None, redis=None,
                       only: int | None = None) -> dict:
    """Evaluate every enabled SLA for the current period, close the previous
    period once, store the standings and raise or clear alarms."""
    from app.alarms.pipeline import _load_scopes
    from app.core.database import AsyncSessionLocal
    from app.models.device import Device
    from app.models.sla import SlaDefinition, SlaStatus
    session_factory = session_factory or AsyncSessionLocal
    now = now or datetime.now(timezone.utc)
    stats = {"slas": 0, "standings": 0, "raised": 0, "cleared": 0}
    wanted: list[alarming.Wanted] = []
    failed: set[int] = set()
    async with session_factory() as session:
        stmt = select(SlaDefinition).where(SlaDefinition.enabled.is_(True))
        if only is not None:
            stmt = stmt.where(SlaDefinition.id == only)
        # Plain copies: a failed SLA rolls the session back, which would
        # expire every ORM object still to be evaluated.
        defs = [snapshot(d) for d in (await session.execute(stmt)).scalars().all()]
        scopes = await _load_scopes(session)
        names = {d.id: d.label for d in (await session.execute(select(Device))).scalars().all()}
        for defn in defs:
            try:
                prev = previous_period(defn.period, now)
                closed = (await session.execute(select(SlaStatus.evaluated_at).where(
                    SlaStatus.sla_id == defn.id, SlaStatus.period_start == prev[0]).limit(1)
                )).scalar_one_or_none()
                if closed is None or closed < prev[1]:
                    final = await evaluate_definition(session, defn, scopes, prev, prev[1])
                    await store(session, defn.id, prev[0], final, now)
                cur = period_bounds(defn.period, now)
                standings = await evaluate_definition(session, defn, scopes, cur, now)
                await store(session, defn.id, cur[0], standings, now)
                await session.commit()
                wanted += wanted_alarms(defn, standings, names)
                stats["slas"] += 1
                stats["standings"] += len(standings)
            except Exception:
                await session.rollback()
                failed.add(defn.id)
                log.exception("SLA %s (%s) evaluation failed", defn.id, defn.name)
        open_now = await alarming.open_alarms(session, "sla")
    def owned(key: str) -> bool:
        # sla:<dev>:sla:<id>:<hash>. With `only`, touch only that SLA's alarms.
        parts = key.split(":")
        try:
            sid = int(parts[3])
        except (IndexError, ValueError):
            return True
        if sid in failed:
            return False          # keep what is open until it evaluates again
        return sid == only if only is not None else True
    res = await alarming.sync("sla", wanted, open_now, now, owned=owned, redis=redis,
                              stale_message="SLA no longer applies")
    stats.update(res)
    stats["failed"] = len(failed)
    return stats

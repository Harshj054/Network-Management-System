"""KPI definitions with period-bound targets and Green/Amber/Red zones.

A KPI is a measured quantity (a metric aggregate, availability, an alarm
count or a device count), a period it is judged over (IST day, ISO week
starting Monday, month, quarter or year) and three numbers:

    direction "higher" (higher is better):  target >= amber >= red
        green  value >= target
        amber  value >= amber
        red    otherwise
    direction "lower" (lower is better):    target <= amber <= red
        green  value <= target
        amber  value <= amber
        red    otherwise

`red` is the floor (or ceiling) of the scale: it is validated, shown and
used as the gauge's far end, but anything that is not amber-or-better is
red. A period-bound override in `targets` replaces all three for the
dates it covers; the newest start date that covers the day wins.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.metrics.tiers import IST, ist_midnight, pick_tier

PERIODS = ("day", "week", "month", "quarter", "year")
SOURCES = ("metric", "availability", "alarms", "devices")
AGGREGATIONS = ("avg", "max", "min", "p95", "sum", "last", "count")
ZONES = ("green", "amber", "red", "unknown")


# ── periods ────────────────────────────────────────────────────────────────

def _ist_date(at: datetime) -> date:
    return at.astimezone(IST).date()


def _start_of(period: str, d: date) -> date:
    if period == "day":
        return d
    if period == "week":
        return d - timedelta(days=d.weekday())
    if period == "month":
        return d.replace(day=1)
    if period == "quarter":
        return d.replace(month=(d.month - 1) // 3 * 3 + 1, day=1)
    if period == "year":
        return d.replace(month=1, day=1)
    raise ValueError(f"unknown period {period!r}")


def _next_start(period: str, start: date) -> date:
    if period == "day":
        return start + timedelta(days=1)
    if period == "week":
        return start + timedelta(days=7)
    months = {"month": 1, "quarter": 3, "year": 12}[period]
    m = start.month - 1 + months
    return start.replace(year=start.year + m // 12, month=m % 12 + 1, day=1)


def _at_midnight(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=IST)


def current_window(period: str, at: datetime) -> tuple[datetime, datetime]:
    """From the start of the IST period containing `at` up to `at`."""
    return _at_midnight(_start_of(period, _ist_date(at))), at


def previous_window(period: str, at: datetime) -> tuple[datetime, datetime]:
    """The whole period before the one containing `at`."""
    this_start = _start_of(period, _ist_date(at))
    prev_start = _start_of(period, this_start - timedelta(days=1))
    return _at_midnight(prev_start), _at_midnight(this_start)


# ── targets and zones ─────────────────────────────────────────────────────

def _d(v) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def validate_thresholds(target: float, amber: float, red: float, direction: str) -> None:
    if direction == "higher" and not (target >= amber >= red):
        raise ValueError("For 'higher is better' the values must satisfy target ≥ amber ≥ red")
    if direction == "lower" and not (target <= amber <= red):
        raise ValueError("For 'lower is better' the values must satisfy target ≤ amber ≤ red")
    if direction not in ("higher", "lower"):
        raise ValueError("direction must be higher or lower")


def validate_targets(entries: list[dict], direction: str) -> list[dict]:
    out = []
    for e in entries or []:
        start, end = _d(e.get("start")), _d(e.get("end"))
        if start is None:
            raise ValueError("Each period target needs a start date")
        if end is not None and end < start:
            raise ValueError("A period target ends before it starts")
        t, a, r = float(e["target"]), float(e["amber"]), float(e["red"])
        validate_thresholds(t, a, r, direction)
        out.append({"start": start.isoformat(), "end": end.isoformat() if end else None,
                    "target": t, "amber": a, "red": r})
    return out


def _g(kpi, key):
    return kpi.get(key) if isinstance(kpi, dict) else getattr(kpi, key)


def target_for(kpi, at: datetime) -> dict:
    """The thresholds in force on the IST day `at` falls on."""
    day = _ist_date(at)
    best = None
    for e in _g(kpi, "targets") or []:
        start, end = _d(e.get("start")), _d(e.get("end"))
        if start is None or start > day or (end is not None and end < day):
            continue
        if best is None or start > best[0]:
            best = (start, e)
    if best:
        e = best[1]
        return {"target": float(e["target"]), "amber": float(e["amber"]),
                "red": float(e["red"]), "override": {"start": e.get("start"), "end": e.get("end")}}
    return {"target": float(_g(kpi, "target")), "amber": float(_g(kpi, "amber")),
            "red": float(_g(kpi, "red")), "override": None}


def zone(value, target, amber, red, direction: str = "higher") -> str:
    if value is None:
        return "unknown"
    if direction == "lower":
        return "green" if value <= target else "amber" if value <= amber else "red"
    return "green" if value >= target else "amber" if value >= amber else "red"


# ── evaluation ────────────────────────────────────────────────────────────

def p95(values: list[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, int(round(0.95 * (len(s) - 1)))))]


def aggregate(values: list[float], how: str) -> float | None:
    vals = [v for v in values if v is not None]
    if how == "count":
        return float(len(vals))
    if not vals:
        return None
    if how == "avg":
        return sum(vals) / len(vals)
    if how == "max":
        return max(vals)
    if how == "min":
        return min(vals)
    if how == "sum":
        return sum(vals)
    if how == "p95":
        return p95(vals)
    if how == "last":
        return vals[-1]
    raise ValueError(f"unknown aggregation {how!r}")


async def metric_value(db: AsyncSession, metric: str, how: str, start: datetime, end: datetime,
                       device_ids) -> tuple[float | None, int]:
    """Aggregate a metric over a window across the scoped devices.

    Summary rows are read from the tier suited to the window. avg uses the
    sample-weighted bucket averages; max/min use the bucket extremes, so a
    spike survives into a monthly figure; last is each series' newest value
    averaged across series; sum adds the per-series averages (a total rate).
    """
    from app.metrics.query import series_rows
    if device_ids is not None and not device_ids:
        return None, 0
    rows = await series_rows(db, pick_tier(start, end), start, end,
                             device_ids=device_ids, metric_names=[metric])
    if not rows:
        return None, 0
    samples = sum(r.samples for r in rows)
    if how == "avg":
        return (sum(r.avg * r.samples for r in rows) / samples if samples else None), samples
    if how == "max":
        return max(r.max for r in rows), samples
    if how == "min":
        return min(r.min for r in rows), samples
    if how == "p95":
        return p95([r.avg for r in rows]), samples
    if how == "count":
        return float(samples), samples
    series: dict = {}
    for r in rows:
        series.setdefault((r.device_id, r.label_hash), []).append(r)
    if how == "last":
        lasts = [max(rs, key=lambda r: r.last_at).last for rs in series.values()]
        return sum(lasts) / len(lasts), samples
    if how == "sum":
        per = [sum(r.avg * r.samples for r in rs) / max(1, sum(r.samples for r in rs))
               for rs in series.values()]
        return sum(per), samples
    raise ValueError(f"unknown aggregation {how!r}")


async def availability_value(db, start, end, device_ids) -> tuple[float | None, int]:
    from app.availability.service import estate_availability
    if device_ids is not None and not device_ids:
        return None, 0
    est = await estate_availability(db, start, end, sorted(device_ids) if device_ids else None)
    return est["mean_availability_pct"], est["devices_with_evidence"]


async def alarm_count(db, start, end, device_ids, severities=None) -> tuple[float, int]:
    from app.models.active_alert import ActiveAlert
    q = select(func.count()).select_from(ActiveAlert).where(
        ActiveAlert.triggered_at >= start, ActiveAlert.triggered_at < end,
        ActiveAlert.state != "suppressed")
    if severities:
        q = q.where(ActiveAlert.severity.in_([s.lower() for s in severities]))
    if device_ids is not None:
        q = q.where(ActiveAlert.device_id.in_(list(device_ids) or [-1]))
    n = (await db.execute(q)).scalar() or 0
    return float(n), int(n)


async def device_measure(db, device_ids, measure: str = "up_pct") -> tuple[float | None, int]:
    from app.models.device import Device
    q = select(Device.status, func.count()).where(func.coalesce(Device.is_hidden, False).is_(False))
    if device_ids is not None:
        q = q.where(Device.id.in_(list(device_ids) or [-1]))
    counts = dict((await db.execute(q.group_by(Device.status))).all())
    total = sum(counts.values())
    up, down = counts.get("up", 0), counts.get("down", 0)
    if measure == "up_count":
        return float(up), total
    if measure == "down_count":
        return float(down), total
    if measure == "total":
        return float(total), total
    return (round(100.0 * up / total, 3) if total else None), total


async def measure(db, kpi, start, end, device_ids) -> tuple[float | None, int]:
    source = _g(kpi, "source")
    scope = _g(kpi, "scope") or {}
    if source == "metric":
        return await metric_value(db, _g(kpi, "metric_name"), _g(kpi, "aggregation") or "avg",
                                  start, end, device_ids)
    if source == "availability":
        return await availability_value(db, start, end, device_ids)
    if source == "alarms":
        return await alarm_count(db, start, end, device_ids, scope.get("severity"))
    if source == "devices":
        return await device_measure(db, device_ids, scope.get("measure") or "up_pct")
    raise ValueError(f"unknown KPI source {source!r}")


def _round(v):
    return None if v is None else round(float(v), 4)


async def evaluate(db: AsyncSession, kpi, scope_ids, at: datetime | None = None) -> dict:
    """Value for the current period to date and for the previous full
    period, each judged against the thresholds in force for it."""
    at = at or datetime.now(timezone.utc)
    period = _g(kpi, "period") or "day"
    direction = _g(kpi, "direction") or "higher"
    start, end = current_window(period, at)
    value, samples = await measure(db, kpi, start, end, scope_ids)
    t = target_for(kpi, at)
    p_start, p_end = previous_window(period, at)
    if _g(kpi, "source") == "devices":
        p_value = None          # a live count has no history
    else:
        p_value, _ = await measure(db, kpi, p_start, p_end, scope_ids)
    pt = target_for(kpi, p_end - timedelta(seconds=1))
    return {
        "kpi_id": _g(kpi, "id"), "name": _g(kpi, "name"), "unit": _g(kpi, "unit"),
        "source": _g(kpi, "source"), "period": period, "direction": direction,
        "value": _round(value), "samples": samples,
        "target": t["target"], "amber": t["amber"], "red": t["red"], "override": t["override"],
        "zone": zone(value, t["target"], t["amber"], t["red"], direction),
        "period_start": start, "period_end": end,
        "previous": {"value": _round(p_value), "start": p_start, "end": p_end,
                     "target": pt["target"], "amber": pt["amber"], "red": pt["red"],
                     "zone": zone(p_value, pt["target"], pt["amber"], pt["red"], direction)},
    }


__all__ = ["PERIODS", "SOURCES", "AGGREGATIONS", "current_window", "previous_window",
           "target_for", "zone", "evaluate", "validate_thresholds", "validate_targets",
           "aggregate", "ist_midnight"]

"""SLA periods and calendars (Tasks 3.2, 3.3), in IST."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def period_bounds(period: str, at: datetime, tz=IST) -> tuple[datetime, datetime]:
    """The calendar week (Monday), month or quarter containing `at`, in `tz`."""
    local = at.astimezone(tz)
    d = local.date()
    if period == "week":
        start = d - timedelta(days=d.weekday())
        end = start + timedelta(days=7)
    elif period == "quarter":
        q0 = (d.month - 1) // 3 * 3 + 1
        start = date(d.year, q0, 1)
        end = date(d.year + (q0 + 3 > 12), (q0 + 3 - 1) % 12 + 1, 1)
    else:
        start = date(d.year, d.month, 1)
        end = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return (datetime.combine(start, time(0), tz), datetime.combine(end, time(0), tz))


def previous_period(period: str, at: datetime, tz=IST) -> tuple[datetime, datetime]:
    start, _ = period_bounds(period, at, tz)
    return period_bounds(period, start - timedelta(seconds=1), tz)


def business_spans(start: datetime, end: datetime, days, open_t: time, close_t: time,
                   tz=IST) -> list[tuple[datetime, datetime]]:
    """The business-hours spans inside [start, end]."""
    out = []
    d = start.astimezone(tz).date() - timedelta(days=1)
    last = end.astimezone(tz).date()
    wanted = set(days or ())
    while d <= last:
        if d.weekday() in wanted:
            s = max(datetime.combine(d, open_t, tz), start)
            e = min(datetime.combine(d, close_t, tz), end)
            if e > s:
                out.append((s, e))
        d += timedelta(days=1)
    return out


def complement(spans, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """[start, end] minus `spans` (sorted, non-overlapping)."""
    out, cursor = [], start
    for s, e in spans:
        if s > cursor:
            out.append((cursor, s))
        cursor = max(cursor, e)
    if cursor < end:
        out.append((cursor, end))
    return out


def seconds(spans) -> float:
    return sum((e - s).total_seconds() for s, e in spans)


def clip(spans, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    return [(max(s, start), min(e, end)) for s, e in spans if e > start and s < end]


def fmt_duration(sec: float) -> str:
    sec = int(round(max(sec, 0)))
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d} d {h} h"
    if h:
        return f"{h} h {m} min"
    if m:
        return f"{m} min"
    return f"{sec} s"

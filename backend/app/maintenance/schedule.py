"""Recurrence expansion for maintenance windows (Task 3.1).

A small, explicit subset of RFC 5545 rather than an RRULE parser: once,
every N days, every N weeks on chosen weekdays, or every N months on a day
of the month (-1 = the last day). Repeats keep the first start's wall-clock
time in the window's time zone (IST by default), and end on a date or after
a number of occurrences -- or never, in which case only the horizon asked
for is expanded.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

# Hard stop for a malformed rule: no window has more occurrences than this
# inside any range we expand.
MAX_STEPS = 20_000


@dataclass(frozen=True)
class Rule:
    starts_at: datetime                  # aware
    duration_minutes: int
    recurrence: str = "none"             # none | daily | weekly | monthly
    interval: int = 1
    weekdays: tuple[int, ...] | None = None
    month_day: int | None = None
    until_date: date | None = None
    occurrence_count: int | None = None
    timezone: str = "Asia/Kolkata"

    @classmethod
    def of(cls, w) -> "Rule":
        return cls(starts_at=w.starts_at, duration_minutes=w.duration_minutes,
                   recurrence=w.recurrence or "none", interval=max(int(w.interval or 1), 1),
                   weekdays=tuple(sorted(set(w.weekdays))) if w.weekdays else None,
                   month_day=w.month_day, until_date=w.until_date,
                   occurrence_count=w.occurrence_count, timezone=w.timezone or "Asia/Kolkata")


def _month_add(y: int, m: int, k: int) -> tuple[int, int]:
    n = y * 12 + (m - 1) + k
    return n // 12, n % 12 + 1


def _starts(rule: Rule):
    """Every start, in order, as aware datetimes (unbounded unless the rule ends)."""
    tz = ZoneInfo(rule.timezone)
    first = rule.starts_at.astimezone(tz)
    clock = first.timetz().replace(tzinfo=None)

    def at(d: date) -> datetime:
        return datetime.combine(d, clock).replace(tzinfo=tz)

    if rule.recurrence == "none":
        yield first
        return
    step = 0
    if rule.recurrence == "daily":
        while step < MAX_STEPS:
            yield at(first.date() + timedelta(days=step * rule.interval))
            step += 1
    elif rule.recurrence == "weekly":
        days = rule.weekdays or (first.weekday(),)
        monday = first.date() - timedelta(days=first.weekday())
        while step < MAX_STEPS:
            week = monday + timedelta(weeks=step * rule.interval)
            for wd in days:
                d = week + timedelta(days=wd)
                if d >= first.date():
                    yield at(d)
            step += 1
    elif rule.recurrence == "monthly":
        want = rule.month_day or first.day
        while step < MAX_STEPS:
            y, m = _month_add(first.year, first.month, step * rule.interval)
            last = calendar.monthrange(y, m)[1]
            d = date(y, m, last if want == -1 else min(want, last))
            if d >= first.date():
                yield at(d)
            step += 1


def expand(rule: Rule, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """Occurrences overlapping [start, end), as (starts_at, ends_at) in UTC-aware form."""
    dur = timedelta(minutes=rule.duration_minutes)
    out: list[tuple[datetime, datetime]] = []
    for n, s in enumerate(_starts(rule)):
        if rule.occurrence_count is not None and n >= rule.occurrence_count:
            break
        if rule.until_date is not None and s.date() > rule.until_date:
            break
        if s >= end:
            break
        e = s + dur
        if e > start:
            out.append((s, e))
    return out


def describe(rule: Rule) -> str:
    """One line for lists: "Every 2 weeks on Sun, 02:00–04:00 IST"."""
    tz = ZoneInfo(rule.timezone)
    first = rule.starts_at.astimezone(tz)
    end = first + timedelta(minutes=rule.duration_minutes)
    zone = "IST" if rule.timezone == "Asia/Kolkata" else rule.timezone
    span = f"{first:%H:%M}–{end:%H:%M} {zone}"
    n = rule.interval
    if rule.recurrence == "none":
        return f"Once, {first:%d %b %Y %H:%M} for {_dur(rule.duration_minutes)} ({zone})"
    if rule.recurrence == "daily":
        head = "Every day" if n == 1 else f"Every {n} days"
    elif rule.recurrence == "weekly":
        names = ", ".join(calendar.day_abbr[d] for d in (rule.weekdays or (first.weekday(),)))
        head = (f"Every week on {names}" if n == 1 else f"Every {n} weeks on {names}")
    else:
        day = rule.month_day or first.day
        which = "the last day" if day == -1 else f"day {day}"
        head = f"Every month on {which}" if n == 1 else f"Every {n} months on {which}"
    tail = ""
    if rule.until_date:
        tail = f", until {rule.until_date:%d %b %Y}"
    elif rule.occurrence_count:
        tail = f", {rule.occurrence_count} times"
    return f"{head}, {span}{tail}"


def _dur(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h} h {m} min" if h and m else (f"{h} h" if h else f"{m} min")

"""Which interval applies to a (device, component, target), and until when.

Pure functions over plain data -- no database, no clock of its own -- so the
poller and the API's "effective schedule" view resolve with the same code
and the precedence rules can be tested exhaustively.

Precedence: the closest object wins, then the more specific component.

    device · component · target        (interfaces/storage only)
    device · component
    device · all
    branch · component / all           nearest branch first, then its parents
    group  · component / all
    critical · component / all         only for devices marked critical
    global · component / all
    built-in default                   app/collection/limits.py

A matched policy gives a fixed interval, "do not poll" (disabled, or a
profile window/default with no interval), or a profile evaluated in its
own timezone. Availability can never be switched off by a policy: a level
that would do so is skipped and resolution carries on down the list, since
a device nobody pings cannot be said to be up or down (stopping monitoring
on purpose is what maintenance windows are for).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from app.collection.contract import AVAILABILITY
from app.collection.limits import limits_for

ALL = "all"
DEFAULT_TIMEZONE = "Asia/Kolkata"


@dataclass(frozen=True)
class WindowDef:
    name: str
    days: int                  # bitmask, Monday = 1 ... Sunday = 64
    start: time
    end: time                  # end <= start crosses midnight
    interval: int | None
    position: int = 0


@dataclass(frozen=True)
class ProfileDef:
    id: int
    name: str
    tz: str
    default_interval: int | None
    windows: tuple[WindowDef, ...] = ()


@dataclass(frozen=True)
class PolicyRow:
    id: int
    scope_type: str
    scope_id: int | None
    component: str
    target: str | None
    interval: int | None
    profile_id: int | None
    enabled: bool = True


@dataclass(frozen=True)
class DeviceScope:
    device_id: int
    group_id: int | None = None
    branch_chain: tuple[int, ...] = ()   # nearest branch first
    is_critical: bool = False


@dataclass(frozen=True)
class Resolution:
    interval: int | None        # None: do not poll
    scope_type: str             # where it came from; "default" for built-in
    scope_id: int | None = None
    policy_id: int | None = None
    profile_id: int | None = None
    window: str | None = None   # active window name, None outside windows
    valid_until: datetime | None = None   # next profile boundary, if any

    @property
    def polled(self) -> bool:
        return self.interval is not None


@dataclass
class PolicyIndex:
    """Policies keyed for lookup, plus the profiles they reference."""
    by_key: dict[tuple, PolicyRow] = field(default_factory=dict)
    profiles: dict[int, ProfileDef] = field(default_factory=dict)

    @classmethod
    def build(cls, policies, profiles) -> "PolicyIndex":
        idx = cls(profiles={p.id: p for p in profiles})
        for row in policies:
            idx.by_key[(row.scope_type, row.scope_id, row.component, row.target)] = row
        return idx

    def device_targets(self, device_id: int, component: str) -> dict[str, PolicyRow]:
        """Target-level policies of one device and component."""
        return {k[3]: row for k, row in self.by_key.items()
                if k[0] == "device" and k[1] == device_id and k[2] == component
                and k[3] is not None}


# ── Profiles ────────────────────────────────────────────────────────────────

def _tz(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TIMEZONE)
    except Exception:
        return ZoneInfo(DEFAULT_TIMEZONE)


def _day_bit(d: datetime) -> int:
    return 1 << d.weekday()


def window_matches(w: WindowDef, local: datetime) -> bool:
    t = local.timetz().replace(tzinfo=None)
    if w.start < w.end:
        return bool(w.days & _day_bit(local)) and w.start <= t < w.end
    # Crosses midnight (or covers a whole day when start == end): the part
    # before midnight belongs to the listed day, the part after it to the
    # day that follows.
    if bool(w.days & _day_bit(local)) and t >= w.start:
        return True
    yesterday = local - timedelta(days=1)
    return bool(w.days & _day_bit(yesterday)) and t < w.end


def _local_at(day: datetime, t: time, tz: ZoneInfo) -> datetime:
    """`t` on the calendar date of `day`, in `tz`, as an aware datetime.

    A wall time skipped by a DST change resolves forward (zoneinfo's fold=0
    behaviour), and a repeated one to its first occurrence.
    """
    return datetime(day.year, day.month, day.day, t.hour, t.minute, t.second, tzinfo=tz)


def next_boundary(profile: ProfileDef, now: datetime) -> datetime | None:
    """The first instant after `now` at which any window starts or ends."""
    if not profile.windows:
        return None
    tz = _tz(profile.tz)
    local_now = now.astimezone(tz)
    best: datetime | None = None
    for offset in range(-1, 9):
        day = local_now + timedelta(days=offset)
        for w in profile.windows:
            # Only the days the window applies to: a Saturday window's end
            # is not a change on a Monday. A window that crosses midnight
            # ends on the day after the one it starts.
            if not w.days & _day_bit(day):
                continue
            end_day = day if w.start < w.end else day + timedelta(days=1)
            for d, t in ((day, w.start), (end_day, w.end)):
                cand = _local_at(d, t, tz).astimezone(timezone.utc)
                if cand > now and (best is None or cand < best):
                    best = cand
    return best


def evaluate_profile(profile: ProfileDef, now: datetime) -> tuple[int | None, str | None, datetime | None]:
    """(interval, active window name, valid_until) for a profile at `now`."""
    local = now.astimezone(_tz(profile.tz))
    for w in sorted(profile.windows, key=lambda w: w.position):
        if window_matches(w, local):
            return w.interval, w.name, next_boundary(profile, now)
    return profile.default_interval, None, next_boundary(profile, now)


# ── Resolution ──────────────────────────────────────────────────────────────

def _levels(scope: DeviceScope, component: str, target: str | None):
    if target is not None:
        yield ("device", scope.device_id, component, target)
    yield ("device", scope.device_id, component, None)
    yield ("device", scope.device_id, ALL, None)
    for b in scope.branch_chain:
        yield ("branch", b, component, None)
        yield ("branch", b, ALL, None)
    if scope.group_id is not None:
        yield ("group", scope.group_id, component, None)
        yield ("group", scope.group_id, ALL, None)
    if scope.is_critical:
        yield ("critical", None, component, None)
        yield ("critical", None, ALL, None)
    yield ("global", None, component, None)
    yield ("global", None, ALL, None)


def resolve(index: PolicyIndex, scope: DeviceScope, component: str,
            target: str | None, now: datetime) -> Resolution:
    limits = limits_for(component)
    soonest_change: datetime | None = None
    for key in _levels(scope, component, target):
        row = index.by_key.get(key)
        if row is None:
            continue
        window = None
        valid_until = None
        if not row.enabled:
            interval = None
        elif row.profile_id is not None:
            profile = index.profiles.get(row.profile_id)
            if profile is None:
                continue
            interval, window, valid_until = evaluate_profile(profile, now)
        else:
            interval = row.interval
        if valid_until and (soonest_change is None or valid_until < soonest_change):
            soonest_change = valid_until
        if interval is None and component == AVAILABILITY:
            continue   # availability cannot be switched off by a policy
        return Resolution(
            interval=limits.clamp(interval) if interval is not None else None,
            scope_type=row.scope_type, scope_id=row.scope_id, policy_id=row.id,
            profile_id=row.profile_id, window=window,
            # A skipped availability level can start applying at its own
            # boundary, so the earliest boundary seen counts.
            valid_until=soonest_change,
        )
    return Resolution(interval=limits.default, scope_type="default",
                      valid_until=soonest_change)

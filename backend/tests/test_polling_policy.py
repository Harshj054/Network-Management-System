"""Polling policy resolution (RFP #18, #19): precedence and time windows."""
from datetime import datetime, time, timezone

import pytest

from app.collection.contract import AVAILABILITY, INTERFACES, STORAGE, SYSTEM
from app.collection.limits import limits_for
from app.collection.policy import (
    DeviceScope, PolicyIndex, PolicyRow, ProfileDef, WindowDef, evaluate_profile,
    next_boundary, resolve, window_matches,
)

MON_FRI = 0b0011111
SAT = 0b0100000
IST = "Asia/Kolkata"

# 2026-12-07 is a Monday. IST is UTC+05:30, so 10:00 IST is 04:30 UTC.
MON_10_IST = datetime(2026, 12, 7, 4, 30, tzinfo=timezone.utc)
MON_19_IST = datetime(2026, 12, 7, 13, 30, tzinfo=timezone.utc)
SAT_11_IST = datetime(2026, 12, 12, 5, 30, tzinfo=timezone.utc)
SUN_11_IST = datetime(2026, 12, 13, 5, 30, tzinfo=timezone.utc)

SCOPE = DeviceScope(device_id=7, group_id=3, branch_chain=(21, 20), is_critical=True)

_ids = iter(range(1, 10_000))


def row(scope_type, scope_id, component, target=None, interval=None,
        profile_id=None, enabled=True):
    return PolicyRow(id=next(_ids), scope_type=scope_type, scope_id=scope_id,
                     component=component, target=target, interval=interval,
                     profile_id=profile_id, enabled=enabled)


OFFICE = ProfileDef(id=1, name="Branch office hours", tz=IST, default_interval=900, windows=(
    WindowDef("Business hours", MON_FRI, time(9), time(18), 60, 0),
    WindowDef("Saturday", SAT, time(9), time(13), 120, 1),
))


def index(*rows, profiles=(OFFICE,)):
    return PolicyIndex.build(rows, profiles)


# ── Precedence ────────────────────────────────────────────────────────────

LADDER = [
    ("device", 7, INTERFACES, "Gi0/0", 31),
    ("device", 7, INTERFACES, None, 32),
    ("device", 7, "all", None, 33),
    ("branch", 21, INTERFACES, None, 34),
    ("branch", 21, "all", None, 35),
    ("branch", 20, INTERFACES, None, 36),
    ("branch", 20, "all", None, 37),
    ("group", 3, INTERFACES, None, 38),
    ("group", 3, "all", None, 39),
    ("critical", None, INTERFACES, None, 40),
    ("critical", None, "all", None, 41),
    ("global", None, INTERFACES, None, 42),
    ("global", None, "all", None, 43),
]


@pytest.mark.parametrize("winner", range(len(LADDER)))
def test_each_level_beats_everything_below_it(winner):
    rows = [row(s, i, c, t, iv) for s, i, c, t, iv in LADDER[winner:]]
    res = resolve(index(*rows), SCOPE, INTERFACES, "Gi0/0", MON_10_IST)
    assert res.interval == LADDER[winner][4]
    assert res.scope_type == LADDER[winner][0]


def test_closest_object_wins_over_component_specificity():
    """A device-wide 'all' beats a group policy naming the component."""
    idx = index(row("device", 7, "all", interval=120), row("group", 3, INTERFACES, interval=30))
    assert resolve(idx, SCOPE, INTERFACES, None, MON_10_IST).interval == 120


def test_no_policy_falls_back_to_the_builtin_default():
    res = resolve(index(), SCOPE, STORAGE, None, MON_10_IST)
    assert res.scope_type == "default"
    assert res.interval == limits_for(STORAGE).default


def test_critical_level_applies_only_to_critical_devices():
    idx = index(row("critical", None, SYSTEM, interval=60))
    assert resolve(idx, SCOPE, SYSTEM, None, MON_10_IST).interval == 60
    plain = DeviceScope(device_id=8, group_id=3)
    assert resolve(idx, plain, SYSTEM, None, MON_10_IST).scope_type == "default"


def test_target_policy_does_not_leak_to_other_interfaces():
    idx = index(row("device", 7, INTERFACES, "Gi0/0", 30), row("global", None, INTERFACES, interval=300))
    assert resolve(idx, SCOPE, INTERFACES, "Gi0/0", MON_10_IST).interval == 30
    assert resolve(idx, SCOPE, INTERFACES, "Gi0/1", MON_10_IST).interval == 300


def test_intervals_are_clamped_to_the_component_limits():
    idx = index(row("global", None, INTERFACES, interval=5), row("global", None, SYSTEM, interval=99999))
    assert resolve(idx, SCOPE, INTERFACES, None, MON_10_IST).interval == limits_for(INTERFACES).minimum
    assert resolve(idx, SCOPE, SYSTEM, None, MON_10_IST).interval == limits_for(SYSTEM).maximum


# ── Disabling ─────────────────────────────────────────────────────────────

def test_disabled_policy_means_do_not_poll():
    idx = index(row("device", 7, INTERFACES, "Gi1/0/48", enabled=False))
    res = resolve(idx, SCOPE, INTERFACES, "Gi1/0/48", MON_10_IST)
    assert res.interval is None and not res.polled


def test_availability_cannot_be_switched_off():
    """A disabled device-wide policy stops SNMP, never the ping."""
    idx = index(row("device", 7, "all", enabled=False), row("global", None, AVAILABILITY, interval=60))
    assert resolve(idx, SCOPE, SYSTEM, None, MON_10_IST).interval is None
    res = resolve(idx, SCOPE, AVAILABILITY, None, MON_10_IST)
    assert res.interval == 60 and res.scope_type == "global"


def test_availability_falls_through_a_profile_gap():
    night_off = ProfileDef(id=2, name="Days only", tz=IST, default_interval=None, windows=(
        WindowDef("Day", 0b1111111, time(8), time(20), 30),))
    idx = index(row("group", 3, "all", profile_id=2), profiles=(night_off,))
    assert resolve(idx, SCOPE, SYSTEM, None, MON_19_IST).interval == 30
    night = datetime(2026, 12, 7, 17, 30, tzinfo=timezone.utc)   # 23:00 IST
    assert resolve(idx, SCOPE, SYSTEM, None, night).interval is None
    assert resolve(idx, SCOPE, AVAILABILITY, None, night).scope_type == "default"


# ── Profiles and windows ──────────────────────────────────────────────────

@pytest.mark.parametrize("when,interval,window", [
    (MON_10_IST, 60, "Business hours"),
    (MON_19_IST, 900, None),
    (SAT_11_IST, 120, "Saturday"),
    (SUN_11_IST, 900, None),
])
def test_business_hours_profile(when, interval, window):
    got_interval, got_window, _ = evaluate_profile(OFFICE, when)
    assert (got_interval, got_window) == (interval, window)


def test_profile_resolves_through_a_group_policy():
    idx = index(row("group", 3, INTERFACES, profile_id=1))
    res = resolve(idx, SCOPE, INTERFACES, None, MON_10_IST)
    assert (res.interval, res.window, res.profile_id) == (60, "Business hours", 1)


def test_boundaries_are_reported_in_utc():
    # Monday 10:00 IST: next change is the end of business hours, 18:00 IST.
    assert next_boundary(OFFICE, MON_10_IST) == datetime(2026, 12, 7, 12, 30, tzinfo=timezone.utc)
    # Friday 19:00 IST: next is Saturday 09:00 IST.
    fri_19 = datetime(2026, 12, 11, 13, 30, tzinfo=timezone.utc)
    assert next_boundary(OFFICE, fri_19) == datetime(2026, 12, 12, 3, 30, tzinfo=timezone.utc)


def test_resolution_carries_the_next_boundary():
    idx = index(row("group", 3, INTERFACES, profile_id=1))
    res = resolve(idx, SCOPE, INTERFACES, None, MON_10_IST)
    assert res.valid_until == datetime(2026, 12, 7, 12, 30, tzinfo=timezone.utc)


def test_window_across_midnight_belongs_to_the_day_it_starts():
    night = WindowDef("Backups", 0b0000001, time(22), time(6), 300)   # Monday night
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(IST)
    assert window_matches(night, datetime(2026, 12, 7, 23, 0, tzinfo=tz))       # Mon 23:00
    assert window_matches(night, datetime(2026, 12, 8, 5, 59, tzinfo=tz))       # Tue 05:59
    assert not window_matches(night, datetime(2026, 12, 8, 6, 0, tzinfo=tz))    # Tue 06:00
    assert not window_matches(night, datetime(2026, 12, 8, 23, 0, tzinfo=tz))   # Tue 23:00
    assert not window_matches(night, datetime(2026, 12, 7, 5, 0, tzinfo=tz))    # Mon 05:00


def test_first_matching_window_wins_on_overlap():
    p = ProfileDef(id=3, name="Overlap", tz=IST, default_interval=600, windows=(
        WindowDef("Wide", MON_FRI, time(8), time(20), 120, position=1),
        WindowDef("Peak", MON_FRI, time(9), time(12), 30, position=0),
    ))
    assert evaluate_profile(p, MON_10_IST)[:2] == (30, "Peak")


def test_dst_zone_boundaries_follow_local_time():
    """09:00 New York is 14:00 UTC in winter and 13:00 UTC in summer."""
    ny = ProfileDef(id=4, name="NY", tz="America/New_York", default_interval=900, windows=(
        WindowDef("Day", 0b1111111, time(9), time(17), 60),))
    winter = datetime(2026, 1, 10, 5, 0, tzinfo=timezone.utc)
    summer = datetime(2026, 7, 10, 5, 0, tzinfo=timezone.utc)
    assert next_boundary(ny, winter) == datetime(2026, 1, 10, 14, 0, tzinfo=timezone.utc)
    assert next_boundary(ny, summer) == datetime(2026, 7, 10, 13, 0, tzinfo=timezone.utc)

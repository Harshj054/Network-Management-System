"""Threshold model v2: states, hysteresis, precedence, messages, live rates,
restart rebuild (Task 2.2, RFP #5, #8, #11)."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.alarms import thresholds as th
from app.alarms.threshold_eval import ThresholdEvaluator, dedup_key_for, simulate
from app.collection.policy import DeviceScope
from app.collection.snmp_helpers import _m
from app.core.database import AsyncSessionLocal
from app.metrics.rates import COUNTER32_MAX
from app.models.active_alert import ActiveAlert
from app.models.device import Device
from app.models.threshold import ThresholdBinding, ThresholdLevel, ThresholdProfile

T0 = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)

CPU = th.ProfileDef(id=1, name="CPU", metric="cpu_utilization", polarity="rising", levels=(
    th.Level("critical", 90, 85), th.Level("warning", 80, 70)))
FREE = th.ProfileDef(id=2, name="Free memory low", metric="memory_utilization",
                     polarity="falling", levels=(th.Level("warning", 15, 20),))


# ── The state machine (plan §3.5 table) ────────────────────────────────────

def test_hysteresis_escalation_and_clear_follow_the_plan_example():
    state, seen = None, []
    for value in (79, 82, 76, 91, 87, 84, 68):
        state = th.next_state(CPU, state, value)
        seen.append(state)
    assert seen == [None, "warning", "warning", "critical", "critical", "warning", None]


def test_no_flapping_between_reset_and_set():
    state = th.next_state(CPU, None, 81)
    for value in (79, 81, 72, 80, 71, 79):
        state = th.next_state(CPU, state, value)
        assert state == "warning"


def test_falling_polarity_is_the_mirror_image():
    assert th.next_state(FREE, None, 16) is None
    assert th.next_state(FREE, None, 14) == "warning"
    assert th.next_state(FREE, "warning", 19) == "warning"
    assert th.next_state(FREE, "warning", 20.5) is None


def test_reset_equal_to_set_behaves_like_the_old_rules():
    legacy = th.ProfileDef(id=3, name="L", metric="cpu_utilization",
                           levels=(th.Level("critical", 90, 90), th.Level("warning", 75, 75)))
    assert th.next_state(legacy, None, 92) == "critical"     # one alarm, not two
    assert th.next_state(legacy, "critical", 80) == "warning"
    assert th.next_state(legacy, "warning", 74) is None


def test_level_validation():
    ok = [th.Level("critical", 90, 85), th.Level("warning", 80, 70)]
    assert th.validate_levels("rising", ok) == []
    errs = th.validate_levels("rising", [th.Level("warning", 80, 85)])
    assert errs and "reset point" in errs[0]
    assert th.validate_levels("falling", [th.Level("warning", 15, 10)])
    assert th.validate_levels("rising", [th.Level("critical", 70, 60), th.Level("warning", 80, 70)])
    assert th.validate_levels("rising", []) == ["Add at least one level"]


def test_precedence_target_device_branch_chain_group_critical_global():
    def b(i, scope_type, scope_id=None, target=None, mode="apply"):
        return th.BindingDef(id=i, profile_id=i, scope_type=scope_type, scope_id=scope_id,
                             target=target, metric="if_in_util_pct", mode=mode)
    profiles = [th.ProfileDef(id=i, name=f"p{i}", metric="if_in_util_pct",
                              levels=(th.Level("warning", 50, 40),)) for i in range(1, 8)]
    bindings = [b(1, "global"), b(2, "critical"), b(3, "group", 10), b(4, "branch", 21),
                b(5, "branch", 20), b(6, "device", 99), b(7, "device", 99, "Gi0/2")]
    index = th.ThresholdIndex.build(bindings, profiles)
    scope = DeviceScope(device_id=99, group_id=10, branch_chain=(20, 21), is_critical=True)
    assert th.resolve(index, scope, "if_in_util_pct", "Gi0/2").profile.id == 7
    assert th.resolve(index, scope, "if_in_util_pct", "Gi0/1").profile.id == 6
    no_device = th.ThresholdIndex.build(bindings[:5], profiles)
    assert th.resolve(no_device, scope, "if_in_util_pct").profile.id == 5   # nearest branch
    plain = DeviceScope(device_id=5)
    assert th.resolve(no_device, plain, "if_in_util_pct").profile.id == 1
    crit = DeviceScope(device_id=5, is_critical=True)
    assert th.resolve(no_device, crit, "if_in_util_pct").profile.id == 2
    # Don't alarm on one interface.
    off = th.ThresholdIndex.build(bindings + [b(8, "device", 99, "Gi0/9", mode="disable")],
                                  profiles)
    eff = th.resolve(off, scope, "if_in_util_pct", "Gi0/9")
    assert not eff.active and eff.off_reason == "disabled"


def test_messages_substitute_known_placeholders_only():
    values = th.message_values(metric="cpu_utilization", value=82.4, level=CPU.levels[1],
                               severity="warning", device="core-sw-01", ip="10.0.0.1", labels={})
    assert th.set_message(CPU, "Warning", values, {}) == \
        "CPU utilisation on core-sw-01 is 82.4% (≥ 80%, Warning)"
    assert th.reset_message(CPU, values, {}) == "CPU utilisation on core-sw-01 back to 82.4% (< 70%)"
    custom = th.render("{device} at {value}{unit} {nope} {0.__class__} {__class__}", values)
    assert custom == "core-sw-01 at 82.4% {nope} {0.__class__} {__class__}"
    bits = th.message_values(metric="if_in_bps", value=950e6, level=th.Level("major", 900e6, 800e6),
                             severity="major", device="r1", ip=None, labels={"interface": "Gi0/1"})
    assert (bits["value"], bits["set"], bits["unit"]) == ("950", "900", " Mbit/s")


def test_simulate_marks_set_change_and_reset():
    pts = [(T0 + timedelta(minutes=5 * i), v) for i, v in enumerate((79, 82, 91, 84, 68))]
    kinds = [e["kind"] for e in simulate(CPU, pts)]
    assert kinds == ["set", "change", "change", "reset"]


# ── The evaluator against the database ─────────────────────────────────────

@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            dev = Device(ip_address="10.8.0.1", hostname="wan-rtr-01", status="up")
            db.add(dev)
            await db.flush()
            cpu = ThresholdProfile(name="CPU", metric_name="cpu_utilization", polarity="rising")
            cpu.levels = [ThresholdLevel(severity="critical", set_value=90, reset_value=85),
                          ThresholdLevel(severity="warning", set_value=80, reset_value=70)]
            util = ThresholdProfile(name="Interface utilisation", metric_name="if_in_util_pct")
            util.levels = [ThresholdLevel(severity="critical", set_value=90, reset_value=80),
                           ThresholdLevel(severity="warning", set_value=70, reset_value=60)]
            backup = ThresholdProfile(name="Backup link", metric_name="if_in_util_pct")
            backup.levels = [ThresholdLevel(severity="minor", set_value=95, reset_value=85)]
            db.add_all([cpu, util, backup])
            await db.flush()
            db.add_all([
                ThresholdBinding(profile_id=cpu.id, scope_type="global", metric_name="cpu_utilization"),
                ThresholdBinding(profile_id=util.id, scope_type="global", metric_name="if_in_util_pct"),
                ThresholdBinding(profile_id=backup.id, scope_type="device", scope_id=dev.id,
                                 target="Gi0/2", metric_name="if_in_util_pct"),
                ThresholdBinding(scope_type="device", scope_id=dev.id, target="Gi0/9",
                                 metric_name="if_in_util_pct", mode="disable"),
            ])
            await db.commit()
            return dev.id
    return run(go())


def open_rows(run):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ActiveAlert).where(ActiveAlert.resolved_at.is_(None))
                                     .order_by(ActiveAlert.id))).scalars().all()
    return run(go())


def iface_rows(dev, at, name, in_bytes, speed=100e6):
    labels = {"interface": name}
    return [_m(at, dev, "if_in_bytes", in_bytes, labels), _m(at, dev, "if_speed_bps", speed, labels)]


def test_one_alarm_per_object_with_escalation_and_clear(run, estate):
    ev = ThresholdEvaluator()
    for i, value in enumerate((82, 91, 84, 68)):
        run(ev([_m(T0 + timedelta(minutes=i), estate, "cpu_utilization", value)]))
        rows = open_rows(run)
        if i == 0:
            assert [(r.severity, r.message) for r in rows] == [
                ("warning", "CPU utilisation on wan-rtr-01 is 82% (≥ 80%, Warning)")]
        if i == 1:
            assert [r.severity for r in rows] == ["critical"]
    assert open_rows(run) == []

    async def all_rows():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ActiveAlert))).scalars().all()
    [row] = run(all_rows())
    assert row.source == "threshold" and row.count == 1
    assert row.clear_message == "CPU utilisation on wan-rtr-01 back to 68% (< 70%)"


def test_live_rates_override_dont_alarm_and_counter_wrap(run, estate):
    ev = ThresholdEvaluator()
    t1 = T0 + timedelta(seconds=60)
    # 92 Mbit/s on a 100 Mbit/s link: 92 %.
    delta = int(92e6 / 8 * 60)
    batch0 = iface_rows(estate, T0, "Gi0/1", 1000) + iface_rows(estate, T0, "Gi0/2", 1000) \
        + iface_rows(estate, T0, "Gi0/9", 1000)
    run(ev(batch0))
    assert open_rows(run) == []   # first sample: no rate yet
    batch1 = iface_rows(estate, t1, "Gi0/1", 1000 + delta) \
        + iface_rows(estate, t1, "Gi0/2", 1000 + delta) + iface_rows(estate, t1, "Gi0/9", 1000 + delta)
    run(ev(batch1))
    rows = open_rows(run)
    # Gi0/1 critical under the global profile; Gi0/2's own profile only
    # starts at 95 %; Gi0/9 is Don't alarm.
    assert [(r.labels["interface"], r.severity, r.metric_name) for r in rows] == [
        ("Gi0/1", "critical", "if_in_util_pct")]

    # A 32-bit wrap is a rate, not a spike or a gap.
    ev2 = ThresholdEvaluator()
    start = COUNTER32_MAX - 1000
    run(ev2(iface_rows(estate, T0, "Gi0/3", start)))
    samples = ev2.samples(iface_rows(estate, t1, "Gi0/3", (start + delta) % COUNTER32_MAX))
    util = [s for s in samples if s[1] == "if_in_util_pct"]
    assert util and abs(util[0][3] - 92.0) < 0.01


def test_restart_rebuilds_state_without_raising_again(run, estate):
    ev = ThresholdEvaluator()
    run(ev([_m(T0, estate, "cpu_utilization", 93)]))
    [row] = open_rows(run)
    fresh = ThresholdEvaluator()
    run(fresh([_m(T0 + timedelta(minutes=1), estate, "cpu_utilization", 88)]))
    [same] = open_rows(run)
    assert same.id == row.id and same.count == 1 and same.severity == "critical"
    run(fresh([_m(T0 + timedelta(minutes=2), estate, "cpu_utilization", 50)]))
    assert open_rows(run) == []


def test_removing_the_binding_closes_the_open_alarm(run, estate):
    ev = ThresholdEvaluator()
    run(ev([_m(T0, estate, "cpu_utilization", 95)]))
    assert len(open_rows(run)) == 1

    async def disable():
        async with AsyncSessionLocal() as db:
            db.add(ThresholdBinding(scope_type="device", scope_id=estate, mode="disable",
                                    metric_name="cpu_utilization"))
            await db.commit()
    run(disable())
    run(ev.reload())
    run(ev([_m(T0 + timedelta(minutes=1), estate, "cpu_utilization", 95)]))
    assert open_rows(run) == []


def test_dedup_key_is_per_object_not_per_profile():
    assert dedup_key_for(5, "if_in_util_pct", {"interface": "Gi0/1"}) != \
        dedup_key_for(5, "if_in_util_pct", {"interface": "Gi0/2"})
    assert dedup_key_for(5, "cpu_utilization", {}) == "threshold:5:cpu_utilization:"

"""The per-object scheduler: plans, timing, overruns, suppression, status."""
from datetime import datetime, time, timedelta, timezone

import pytest

from app.collection import contract
from app.collection import scheduler as sched
from app.collection.contract import (
    AVAILABILITY, INTERFACES, SYSTEM, CollectResult, DeviceRef,
)
from app.collection.policy import (
    DeviceScope, PolicyIndex, PolicyRow, ProfileDef, WindowDef,
)

NOW = datetime(2026, 12, 7, 4, 30, tzinfo=timezone.utc)     # Monday 10:00 IST
_ids = iter(range(1, 10_000))


class FakeCollector:
    def __init__(self, name, requires_snmp=True, supports_targets=False):
        self.name = name
        self.requires_snmp = requires_snmp
        self.supports_targets = supports_targets
        self.default_interval = 30
        self.min_interval = 10
        self.max_interval = 3600
        self.calls = []
        self.result = CollectResult()

    async def collect(self, ctx):
        self.calls.append(ctx)
        return self.result


@pytest.fixture
def fakes(monkeypatch):
    registry = {
        AVAILABILITY: FakeCollector(AVAILABILITY, requires_snmp=False),
        SYSTEM: FakeCollector(SYSTEM),
        INTERFACES: FakeCollector(INTERFACES, supports_targets=True),
    }
    monkeypatch.setattr(contract, "REGISTRY", registry)
    monkeypatch.setattr(sched, "COMPONENTS", (AVAILABILITY, SYSTEM, INTERFACES))
    return registry


def row(scope_type, scope_id, component, target=None, interval=None, profile_id=None,
        enabled=True):
    return PolicyRow(id=next(_ids), scope_type=scope_type, scope_id=scope_id,
                     component=component, target=target, interval=interval,
                     profile_id=profile_id, enabled=enabled)


def snapshot(*rows, devices=None, profiles=()):
    devices = devices or {1: DeviceRef(id=1, ip="10.0.0.1", snmp_community="public",
                                       status="up", snmp_status="on")}
    return sched.Snapshot(
        devices=devices,
        scopes={d: DeviceScope(device_id=d, group_id=3) for d in devices},
        index=PolicyIndex.build(rows, profiles),
    )


def jobs_by_label(specs):
    return {(s.device_id, s.label): s for s in specs}


# ── Planning ──────────────────────────────────────────────────────────────

def test_defaults_give_one_job_per_component(fakes):
    specs, boundary = sched.build_jobs(snapshot(), NOW)
    assert {s.label for s in specs} == {"availability:*", "system:*", "interfaces:*"}
    assert all(s.interval == 30 for s in specs if s.component != "storage")
    assert boundary is None


def test_fast_uplink_gets_its_own_job_and_leaves_the_catch_all(fakes):
    snap = snapshot(row("global", None, INTERFACES, interval=300),
                    row("device", 1, INTERFACES, "Gi0/0", 30))
    specs = jobs_by_label(sched.build_jobs(snap, NOW)[0])
    uplink = specs[(1, "interfaces:Gi0/0")]
    rest = specs[(1, "interfaces:*")]
    assert (uplink.interval, uplink.targets) == (30, frozenset({"Gi0/0"}))
    assert rest.interval == 300 and rest.exclude == frozenset({"Gi0/0"})


def test_interfaces_with_the_same_interval_share_a_job(fakes):
    snap = snapshot(row("device", 1, INTERFACES, "Gi0/0", 30),
                    row("device", 1, INTERFACES, "Gi0/1", 30),
                    row("global", None, INTERFACES, interval=300))
    specs = jobs_by_label(sched.build_jobs(snap, NOW)[0])
    assert specs[(1, "interfaces:Gi0/0,Gi0/1")].targets == frozenset({"Gi0/0", "Gi0/1"})


def test_target_matching_the_catch_all_rides_along(fakes):
    snap = snapshot(row("device", 1, INTERFACES, "Gi0/0", 30))
    specs = jobs_by_label(sched.build_jobs(snap, NOW)[0])
    assert (1, "interfaces:Gi0/0") not in specs
    assert specs[(1, "interfaces:*")].exclude == frozenset()


def test_disabled_port_is_excluded_and_not_polled(fakes):
    snap = snapshot(row("device", 1, INTERFACES, "Gi1/0/48", enabled=False))
    specs = sched.build_jobs(snap, NOW)[0]
    assert [s.label for s in specs if s.component == INTERFACES] == ["interfaces:*"]
    assert jobs_by_label(specs)[(1, "interfaces:*")].exclude == frozenset({"Gi1/0/48"})


def test_device_without_snmp_is_still_pinged(fakes):
    """The legacy loop dropped devices with no SNMP credential entirely."""
    devices = {2: DeviceRef(id=2, ip="10.0.0.2", snmp_community=None)}
    specs = sched.build_jobs(snapshot(devices=devices), NOW)[0]
    assert [s.label for s in specs] == ["availability:*"]


def test_profile_boundary_is_returned_for_replanning(fakes):
    office = ProfileDef(id=9, name="Office", tz="Asia/Kolkata", default_interval=900, windows=(
        WindowDef("Business hours", 0b0011111, time(9), time(18), 60),))
    snap = snapshot(row("group", 3, INTERFACES, profile_id=9), profiles=(office,))
    specs, boundary = sched.build_jobs(snap, NOW)
    assert jobs_by_label(specs)[(1, "interfaces:*")].interval == 60
    assert boundary == datetime(2026, 12, 7, 12, 30, tzinfo=timezone.utc)   # 18:00 IST


# ── Timing ────────────────────────────────────────────────────────────────

def spec(interval=30, key=(1, SYSTEM, "*")):
    from app.collection.policy import Resolution
    return sched.JobSpec(key=key, device_id=1, component=SYSTEM, targets=None,
                         exclude=frozenset(), interval=interval,
                         resolution=Resolution(interval=interval, scope_type="default"))


def test_new_jobs_are_staggered_within_one_interval():
    offsets = [sched.stagger((d, SYSTEM, "*"), 30) for d in range(200)]
    assert all(0 <= o < 30 for o in offsets)
    assert len({round(o) for o in offsets}) > 20       # spread, not clumped
    assert sched.stagger((5, SYSTEM, "*"), 30) == sched.stagger((5, SYSTEM, "*"), 30)


def test_shrinking_interval_takes_effect_at_once():
    job = sched.Job(spec=spec(900), next_due=1000.0 + 900, last_run_mono=1000.0)
    merged = sched.merge_plan({job.spec.key: job}, [spec(60)], now_mono=1030.0)
    assert merged[job.spec.key].next_due == 1060.0


def test_growing_interval_keeps_the_queued_run():
    job = sched.Job(spec=spec(60), next_due=1060.0, last_run_mono=1000.0)
    merged = sched.merge_plan({job.spec.key: job}, [spec(900)], now_mono=1030.0)
    assert merged[job.spec.key].next_due == 1060.0
    assert merged[job.spec.key].spec.interval == 900


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make_scheduler(clock, snap):
    async def loader():
        return snap
    return sched.Scheduler(None, loader=loader, mono=clock, clock=lambda: NOW)


def test_fixed_rate_without_drift(run, fakes):
    clock = Clock()
    s = make_scheduler(clock, snapshot())
    run(s.replan())
    job = s.jobs[(1, SYSTEM, "*")]
    first_due = job.next_due
    clock.t = first_due + 7            # dispatched late
    s._spawn = lambda coro: coro.close()   # timing only; do not run the job
    s._dispatch(job, clock.t)
    assert job.next_due == first_due + 30    # still on the grid, not late + 30


def test_overrun_is_skipped_not_stacked(run, fakes):
    clock = Clock()
    s = make_scheduler(clock, snapshot())
    run(s.replan())
    job = s.jobs[(1, SYSTEM, "*")]
    job.running = True
    s._dispatch(job, clock.t)
    assert job.overruns == 1


def test_suppressed_device_is_not_polled(run, fakes, monkeypatch):
    async def suppressed(at):
        return {1}
    monkeypatch.setattr(sched.windows, "suppressed_devices", suppressed)
    clock = Clock()
    s = make_scheduler(clock, snapshot())
    run(s.replan())
    clock.t += 60
    run(s.tick())
    assert all(j.skipped >= 1 for j in s.jobs.values())
    assert not any(c.calls for c in fakes.values())


def test_unreachable_device_skips_snmp_but_keeps_pinging(run, fakes):
    clock = Clock()
    devices = {1: DeviceRef(id=1, ip="10.0.0.1", snmp_community="public",
                            status="down", snmp_status="off")}
    s = make_scheduler(clock, snapshot(devices=devices))
    run(s.replan())
    s.runtime[1].reachable = False
    s._dispatch(s.jobs[(1, SYSTEM, "*")], clock.t)
    assert s.jobs[(1, SYSTEM, "*")].skipped == 1


def test_poll_now_brings_every_job_of_the_device_forward(run, fakes):
    clock = Clock()
    s = make_scheduler(clock, snapshot())
    run(s.replan())
    assert s.poll_now(1) == 3
    assert all(j.next_due <= clock.t for j in s.jobs.values())


# ── Down detection ────────────────────────────────────────────────────────

def test_down_after_three_failures(fakes):
    s = make_scheduler(Clock(), snapshot())
    fail = CollectResult(reachable=False)
    t = NOW
    assert s.decide_status(1, "up", fail, t) == "up"
    assert s.decide_status(1, "up", fail, t + timedelta(seconds=20)) == "up"
    assert s.decide_status(1, "up", fail, t + timedelta(seconds=40)) == "down"


def test_down_after_ninety_seconds_even_with_fewer_failures(fakes):
    s = make_scheduler(Clock(), snapshot())
    fail = CollectResult(reachable=False)
    assert s.decide_status(1, "up", fail, NOW) == "up"
    assert s.decide_status(1, "up", fail, NOW + timedelta(seconds=95)) == "down"


def test_one_good_ping_resets_the_count(fakes):
    s = make_scheduler(Clock(), snapshot())
    fail, ok = CollectResult(reachable=False), CollectResult(reachable=True)
    s.decide_status(1, "up", fail, NOW)
    s.decide_status(1, "up", fail, NOW + timedelta(seconds=20))
    assert s.decide_status(1, "up", ok, NOW + timedelta(seconds=40)) == "up"
    assert s.decide_status(1, "up", fail, NOW + timedelta(seconds=60)) == "up"


# ── Settings messages ─────────────────────────────────────────────────────

def test_config_message_requests_a_replan(fakes):
    s = make_scheduler(Clock(), snapshot())
    s.replan_requested = False
    s.handle_config_message(b'{"type": "config"}')
    assert s.replan_requested


def test_poll_now_for_an_unplanned_device_plans_it_first(run, fakes):
    s = make_scheduler(Clock(), snapshot())
    run(s.replan())
    s.handle_config_message('{"type": "poll_now", "device_id": 99}')
    assert s.replan_requested and 99 in s.pending_poll_now

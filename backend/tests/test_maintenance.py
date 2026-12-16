"""Maintenance windows (Task 3.1, RFP #20): recurrence, occurrences that
keep their history, the K3 check for polling and alarms, the SLA clock, the
API and its audit trail."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.alarms.contract import AlarmEvent, Severity, raise_alarm
from app.alarms.pipeline import get_pipeline
from app.api.deps import get_current_user
from app.api.routes import maintenance as routes
from app.core import windows
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.maintenance import service
from app.maintenance.schedule import Rule, describe, expand
from app.models.active_alert import ActiveAlert
from app.models.audit_event import AuditEvent
from app.models.availability import DeviceStateChange, PollerRun
from app.models.device import Device
from app.models.maintenance import MaintenanceOccurrence, MaintenanceWindow
from app.models.user import User

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def ist(y, mo, d, h=0, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=IST)


# ── Recurrence ─────────────────────────────────────────────────────────────

def test_once_daily_weekly_monthly_expand_in_ist():
    once = Rule(starts_at=ist(2026, 12, 6, 2), duration_minutes=120)
    assert expand(once, ist(2026, 12, 1), ist(2027, 1, 1)) == [
        (ist(2026, 12, 6, 2), ist(2026, 12, 6, 4))]

    daily = Rule(starts_at=ist(2026, 12, 1, 23, 30), duration_minutes=60, recurrence="daily",
                 interval=2, occurrence_count=3)
    assert [s for s, _ in expand(daily, ist(2026, 11, 1), ist(2027, 2, 1))] == [
        ist(2026, 12, 1, 23, 30), ist(2026, 12, 3, 23, 30), ist(2026, 12, 5, 23, 30)]

    # Every second week on Tuesday and Sunday, starting Wednesday 2 Dec.
    weekly = Rule(starts_at=ist(2026, 12, 2, 2), duration_minutes=30, recurrence="weekly",
                  interval=2, weekdays=(1, 6), until_date=date(2026, 12, 31))
    assert [s.date() for s, _ in expand(weekly, ist(2026, 12, 1), ist(2027, 1, 31))] == [
        date(2026, 12, 6), date(2026, 12, 15), date(2026, 12, 20), date(2026, 12, 29)]

    last = Rule(starts_at=ist(2027, 1, 31, 1), duration_minutes=60, recurrence="monthly",
                month_day=-1, occurrence_count=3)
    assert [s.date() for s, _ in expand(last, ist(2027, 1, 1), ist(2028, 1, 1))] == [
        date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31)]
    # 31st in a 30-day month falls on the 30th.
    thirty_first = Rule(starts_at=ist(2027, 3, 31, 1), duration_minutes=60,
                        recurrence="monthly", occurrence_count=2)
    assert [s.date() for s, _ in expand(thirty_first, ist(2027, 1, 1), ist(2028, 1, 1))] == [
        date(2027, 3, 31), date(2027, 4, 30)]


def test_expand_returns_spans_overlapping_the_range_only():
    daily = Rule(starts_at=ist(2026, 12, 1, 23), duration_minutes=120, recurrence="daily")
    spans = expand(daily, ist(2026, 12, 3, 0, 30), ist(2026, 12, 4, 0))
    # 2 Dec 23:00–01:00 still running at 00:30 on the 3rd; 3 Dec 23:00 starts before the end.
    assert [s for s, _ in spans] == [ist(2026, 12, 2, 23), ist(2026, 12, 3, 23)]


def test_describe_reads_like_a_person_wrote_it():
    r = Rule(starts_at=ist(2026, 12, 6, 2), duration_minutes=150, recurrence="weekly",
             interval=2, weekdays=(6,), until_date=date(2027, 3, 1))
    assert describe(r) == "Every 2 weeks on Sun, 02:00–04:30 IST, until 01 Mar 2027"
    assert describe(Rule(starts_at=ist(2026, 12, 6, 2), duration_minutes=90)) == \
        "Once, 06 Dec 2026 02:00 for 1 h 30 min (IST)"


# ── Fixtures ───────────────────────────────────────────────────────────────

@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="mw-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="mw-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            core = Device(ip_address="10.4.0.1", hostname="core", status="up")
            edge = Device(ip_address="10.4.0.2", hostname="edge", status="up")
            db.add_all([admin, op, core, edge])
            await db.commit()
            for o in (admin, op, core, edge):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, core=core.id, edge=edge.id)
    return run(go())


def call(run, user, method, path, json=None):
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_current_user] = lambda: user

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.request(method, path, json=json)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


def window_body(**kw):
    body = {"name": "Core switch upgrade", "scope_type": "device",
            "starts_at": (NOW - timedelta(minutes=30)).isoformat(), "duration_minutes": 120,
            "reason": "CHG-1042"}
    body.update(kw)
    return body


def occurrences(run, window_id=None):
    async def go():
        async with AsyncSessionLocal() as db:
            stmt = select(MaintenanceOccurrence).order_by(MaintenanceOccurrence.starts_at)
            if window_id is not None:
                stmt = stmt.where(MaintenanceOccurrence.window_id == window_id)
            return (await db.execute(stmt)).scalars().all()
    return run(go())


# ── API ────────────────────────────────────────────────────────────────────

def test_create_is_audited_and_running_now(run, estate, events):
    code, w = call(run, estate.op, "POST", "/maintenance",
                   window_body(scope_ids=[estate.core]))
    assert code == 201, w
    assert w["state"] == "active" and w["current"] and w["scope_labels"] == ["core"]
    assert w["schedule_text"].startswith("Once,")
    assert {e.object_type for e in events()} >= {"maintenance_window"}
    code, active = call(run, estate.op, "GET", "/maintenance/active")
    assert list(active["devices"]) == [str(estate.core)]


def test_permissions_and_validation(run, estate):
    op = estate.op
    assert call(run, op, "POST", "/maintenance",
                window_body(scope_type="all"))[0] == 403
    assert call(run, op, "POST", "/maintenance", window_body(scope_ids=[])) [0] == 422
    assert call(run, op, "POST", "/maintenance",
                window_body(scope_ids=[estate.core], suppress_polling=False,
                            suppress_alarms=False, pause_sla=False))[0] == 422
    assert call(run, op, "POST", "/maintenance",
                window_body(scope_ids=[estate.core], components=["bogus"]))[0] == 422
    assert call(run, op, "POST", "/maintenance",
                window_body(scope_ids=[99999]))[0] == 404
    assert call(run, estate.admin, "POST", "/maintenance",
                window_body(scope_type="all", recurrence="weekly", weekdays=[6],
                            until_date="2027-01-31", occurrence_count=3))[0] == 422


def test_editing_keeps_history_and_end_now_is_audited(run, estate):
    admin = estate.admin
    start = NOW - timedelta(days=2, minutes=30)
    code, w = call(run, admin, "POST", "/maintenance", window_body(
        scope_ids=[estate.core], recurrence="daily", starts_at=start.isoformat(),
        duration_minutes=60))
    assert code == 201 and w["state"] == "active"
    # Spans already over are never written after the fact...
    assert all(o.ends_at > NOW for o in occurrences(run, w["id"]))

    # ...so give the window the two days of history it would have had.
    async def history():
        async with AsyncSessionLocal() as db:
            for d in (2, 1):
                s0 = start + timedelta(days=2 - d)
                db.add(MaintenanceOccurrence(
                    window_id=w["id"], name=w["name"], starts_at=s0,
                    ends_at=s0 + timedelta(minutes=60), scope_type="device",
                    scope_ids=[estate.core], suppress_polling=True, suppress_alarms=True,
                    pause_sla=True))
            await db.commit()
    run(history())
    past = [o for o in occurrences(run, w["id"]) if o.ends_at <= NOW]
    assert len(past) == 2
    # Make it shorter: the past ones stay exactly as they were.
    code, w2 = call(run, admin, "PUT", f"/maintenance/{w['id']}", window_body(
        scope_ids=[estate.core], recurrence="daily", starts_at=start.isoformat(),
        duration_minutes=45))
    after = occurrences(run, w["id"])
    assert [(o.starts_at, o.ends_at) for o in after if o.ends_at <= NOW - timedelta(minutes=20)][:2] \
        == [(o.starts_at, o.ends_at) for o in past]
    assert all((o.ends_at - o.starts_at) == timedelta(minutes=45)
               for o in after if o.starts_at > NOW)
    code, ended = call(run, admin, "POST", f"/maintenance/{w['id']}/end")
    assert code == 200 and ended["state"] == "upcoming"
    assert call(run, admin, "POST", f"/maintenance/{w['id']}/end")[0] == 409

    async def audit_rows():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(AuditEvent).where(
                AuditEvent.action == "maintenance.end"))).scalars().all()
    assert len(run(audit_rows())) == 1
    # Deleted: future gone, the past is still the SLA record.
    assert call(run, admin, "DELETE", f"/maintenance/{w['id']}")[0] == 204
    left = occurrences(run)
    assert left and all(o.window_id is None and o.ends_at <= datetime.now(timezone.utc)
                        for o in left)


def test_preview_lists_the_next_occurrences(run, estate):
    code, p = call(run, estate.op, "POST", "/maintenance/preview", window_body(
        scope_ids=[estate.core], recurrence="weekly", weekdays=[0, 3],
        starts_at=(NOW + timedelta(days=1)).isoformat(), occurrence_count=5))
    assert code == 200 and len(p["occurrences"]) == 5
    assert p["schedule_text"].startswith("Every week on Mon, Thu")


# ── K3: polling and alarms ─────────────────────────────────────────────────

def add_occurrence(run, *, scope_type="device", scope_ids=None, components=None,
                   start=None, end=None, polling=True, alarms=True, sla=True):
    async def go():
        async with AsyncSessionLocal() as db:
            w = MaintenanceWindow(name="mw", scope_type=scope_type, scope_ids=scope_ids,
                                  components=components, starts_at=start or NOW - timedelta(hours=1),
                                  duration_minutes=60, suppress_polling=polling,
                                  suppress_alarms=alarms, pause_sla=sla)
            db.add(w)
            await db.flush()
            o = MaintenanceOccurrence(window_id=w.id, name="mw", starts_at=start or NOW - timedelta(hours=1),
                                      ends_at=end or NOW + timedelta(hours=1), scope_type=scope_type,
                                      scope_ids=scope_ids, components=components,
                                      suppress_polling=polling, suppress_alarms=alarms,
                                      pause_sla=sla)
            db.add(o)
            await db.commit()
            return w.id
    wid = run(go())
    service.CACHE.invalidate()
    return wid


def test_k3_device_component_and_estate_windows(run, estate):
    wid = add_occurrence(run, scope_ids=[estate.core])
    assert run(windows.is_suppressed(estate.core, None, NOW))
    assert not run(windows.is_suppressed(estate.edge, None, NOW))
    assert run(windows.suppressing_window(estate.core, "interfaces", NOW)) == f"window:{wid}"
    assert run(windows.suppressed_devices(NOW)) == {estate.core}
    assert not run(windows.is_suppressed(estate.core, None, NOW + timedelta(hours=2)))

    add_occurrence(run, scope_ids=[estate.edge], components=["interfaces"])
    assert run(windows.suppressed_components(NOW)) == {estate.edge: frozenset({"interfaces"})}
    assert run(windows.is_suppressed(estate.edge, "interfaces", NOW))
    # A device-wide alarm (CPU) is not hidden by an interfaces-only window.
    assert not run(windows.is_suppressed(estate.edge, None, NOW))
    assert estate.edge not in run(windows.suppressed_devices(NOW))

    add_occurrence(run, scope_type="all", polling=False)
    assert run(windows.is_suppressed(estate.edge, None, NOW))
    assert run(windows.suppressed_devices(NOW)) == {estate.core}   # alarms only


def test_scheduler_skips_only_the_components_in_maintenance(run, estate):
    from app.collection import scheduler as sched
    from app.collection.contract import AVAILABILITY, INTERFACES
    s = sched.Scheduler(None)
    s._suppressed_parts = {7: frozenset({INTERFACES})}
    spawned = []
    s._spawn = lambda coro: spawned.append(coro.close())
    s.devices = {7: SimpleNamespace(id=7)}
    s.runtime = {7: SimpleNamespace(reachable=True)}
    job_if = SimpleNamespace(spec=SimpleNamespace(device_id=7, component=INTERFACES, interval=60),
                             skipped=0, running=False, overruns=0)
    job_av = SimpleNamespace(spec=SimpleNamespace(device_id=7, component=AVAILABILITY, interval=60),
                             skipped=0, running=False, overruns=0)
    s._reschedule = lambda job, now: None
    s._run_job = lambda job, dev: _noop()
    s._dispatch(job_if, 0.0)
    s._dispatch(job_av, 0.0)
    assert job_if.skipped == 1 and job_av.skipped == 0 and len(spawned) == 1


async def _noop():
    return None


def test_alarms_in_a_window_are_hidden_then_released(run, estate):
    wid = add_occurrence(run, scope_ids=[estate.core], start=NOW - timedelta(minutes=10),
                         end=NOW + timedelta(minutes=10))
    out = run(raise_alarm(AlarmEvent(source="availability", device_id=estate.core,
                                     severity=Severity.MAJOR, message="Device unreachable: core",
                                     at=NOW, rule_ref="unreachable")))
    assert (out.state, out.suppressed_by) == ("suppressed", f"window:{wid}")
    run(get_pipeline().sweep(now=NOW + timedelta(minutes=5)))

    async def row():
        async with AsyncSessionLocal() as db:
            return await db.get(ActiveAlert, out.alert_id)
    assert run(row()).state == "suppressed"
    run(get_pipeline().sweep(now=NOW + timedelta(minutes=11)))
    assert (run(row()).state, run(row()).suppressed_by) == ("active", None)


def test_a_window_that_starts_hides_what_is_already_open(run, estate):
    pipe = get_pipeline()
    out = run(raise_alarm(AlarmEvent(source="threshold", device_id=estate.core,
                                     severity=Severity.MAJOR, message="CPU high", at=NOW,
                                     rule_ref="cpu_utilization", metric_name="cpu_utilization")))
    run(pipe.sweep(now=NOW))                       # remembers: no window running
    wid = add_occurrence(run, scope_ids=[estate.core])
    stats = run(pipe.sweep(now=NOW))
    assert stats["window_hidden"] == 1

    async def row():
        async with AsyncSessionLocal() as db:
            return await db.get(ActiveAlert, out.alert_id)
    assert run(row()).suppressed_by == f"window:{wid}"


# ── The SLA clock ──────────────────────────────────────────────────────────

def test_downtime_inside_maintenance_is_not_counted(run, estate):
    from app.availability.service import device_availability, reliability
    t0 = NOW - timedelta(hours=6)

    async def seed():
        async with AsyncSessionLocal() as db:
            db.add(PollerRun(started_at=t0 - timedelta(hours=1), last_seen_at=NOW))
            db.add_all([
                DeviceStateChange(device_id=estate.core, state="up", changed_at=t0),
                DeviceStateChange(device_id=estate.core, state="down", previous_state="up",
                                  changed_at=t0 + timedelta(hours=1)),
                DeviceStateChange(device_id=estate.core, state="up", previous_state="down",
                                  changed_at=t0 + timedelta(hours=2)),
                DeviceStateChange(device_id=estate.core, state="down", previous_state="up",
                                  changed_at=t0 + timedelta(hours=4)),
                DeviceStateChange(device_id=estate.core, state="up", previous_state="down",
                                  changed_at=t0 + timedelta(hours=4, minutes=30)),
            ])
            await db.commit()
    run(seed())
    # The first outage (hour 1–2) was planned work.
    add_occurrence(run, scope_ids=[estate.core], start=t0 + timedelta(minutes=50),
                   end=t0 + timedelta(hours=2, minutes=10))

    async def measure(exclude=True):
        async with AsyncSessionLocal() as db:
            per = await device_availability(db, t0, NOW, [estate.core],
                                            exclude_maintenance=exclude)
            rel = await reliability(db, t0, NOW, per_device=per, device_ids=[estate.core])
            return per[estate.core], rel
    with_, rel = run(measure())
    without, _ = run(measure(False))
    assert without["down_seconds"] == 5400 and without["outages"] == 2
    assert with_["down_seconds"] == 1800 and with_["outages"] == 1
    assert with_["maintenance_seconds"] == pytest.approx(80 * 60)
    assert with_["observed_seconds"] == pytest.approx(6 * 3600 - 80 * 60)
    assert rel["failures"] == 1


def test_components_without_availability_do_not_stop_the_clock(run, estate):
    add_occurrence(run, scope_ids=[estate.core], components=["interfaces"])

    async def pauses():
        async with AsyncSessionLocal() as db:
            return (await service.sla_pauses(db, NOW - timedelta(hours=2), NOW),
                    await service.sla_pauses(db, NOW - timedelta(hours=2), NOW,
                                             components=("availability", "interfaces")))
    device_sla, link_sla = run(pauses())
    assert device_sla == {} and list(link_sla) == [estate.core]

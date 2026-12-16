"""SLA targets (Task 3.2, RFP #6): periods and calendars, error budget,
maintenance and business hours left out, performance targets from the
5-minute rollups, breach and early-warning alarms through K1, the API."""
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.api.deps import get_current_user
from app.api.routes import sla as routes
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.maintenance import service as maint
from app.models.active_alert import ActiveAlert
from app.models.availability import DeviceStateChange, PollerRun
from app.models.device import Device
from app.models.maintenance import MaintenanceOccurrence
from app.models.metric_rollup import MetricRollup5m
from app.models.sla import SlaDefinition, SlaPerformanceTarget, SlaStatus
from app.models.user import User
from app.sla import service
from app.sla.calendar import business_spans, complement, period_bounds, previous_period

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime.now(timezone.utc).replace(microsecond=0)
PS, PE = period_bounds("month", NOW)


# ── Calendar ───────────────────────────────────────────────────────────────

def test_periods_are_ist_calendar_periods():
    at = datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)     # 1 Jan 01:30 IST
    assert period_bounds("month", at) == (datetime(2027, 1, 1, tzinfo=IST),
                                          datetime(2027, 2, 1, tzinfo=IST))
    assert period_bounds("quarter", datetime(2026, 11, 5, tzinfo=IST)) == (
        datetime(2026, 10, 1, tzinfo=IST), datetime(2027, 1, 1, tzinfo=IST))
    assert period_bounds("week", datetime(2026, 12, 6, 12, tzinfo=IST))[0] == \
        datetime(2026, 11, 30, tzinfo=IST)
    assert previous_period("month", datetime(2027, 1, 10, tzinfo=IST))[0] == \
        datetime(2026, 12, 1, tzinfo=IST)


def test_business_hours_and_their_complement():
    s, e = datetime(2026, 12, 4, tzinfo=IST), datetime(2026, 12, 7, tzinfo=IST)  # Fri–Sun
    spans = business_spans(s, e, [0, 1, 2, 3, 4], time(9), time(18))
    assert spans == [(datetime(2026, 12, 4, 9, tzinfo=IST), datetime(2026, 12, 4, 18, tzinfo=IST))]
    assert len(complement(spans, s, e)) == 2


def test_judge():
    assert service.judge(0, 100, 0, 80) == ("no_data", None)
    assert service.judge(50, 100, 10, 80) == ("ok", 50.0)
    assert service.judge(85, 100, 10, 80) == ("warning", 85.0)
    assert service.judge(101, 100, 10, 80) == ("breached", 101.0)
    assert service.judge(1, 0, 10, 80)[0] == "breached"


# ── Evaluation ─────────────────────────────────────────────────────────────

@pytest.fixture
def estate(run):
    """Two devices watched since the period began; `core` was down for two
    hours, starting an hour in; `edge` never."""
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="sla-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="sla-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            core = Device(ip_address="10.5.0.1", hostname="core", status="up", is_critical=True)
            edge = Device(ip_address="10.5.0.2", hostname="edge", status="up")
            db.add_all([admin, op, core, edge])
            await db.flush()
            db.add(PollerRun(started_at=PS - timedelta(hours=1), last_seen_at=NOW))
            down_at = PS + timedelta(hours=1)
            db.add_all([
                DeviceStateChange(device_id=core.id, state="up", changed_at=PS - timedelta(hours=1)),
                DeviceStateChange(device_id=core.id, state="down", previous_state="up",
                                  changed_at=down_at),
                DeviceStateChange(device_id=core.id, state="up", previous_state="down",
                                  changed_at=down_at + timedelta(hours=2)),
                DeviceStateChange(device_id=edge.id, state="up", changed_at=PS - timedelta(hours=1)),
            ])
            await db.commit()
            for o in (admin, op, core, edge):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, core=core.id, edge=edge.id,
                                   down_at=down_at)
    if NOW - PS < timedelta(hours=4):
        pytest.skip("too early in the month for this fixture")
    return run(go())


def sla(run, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            targets = kw.pop("targets", [])
            d = SlaDefinition(name=kw.pop("name", "Core availability"), scope_type="all",
                              period="month", **kw)
            d.targets = [SlaPerformanceTarget(**t) for t in targets]
            db.add(d)
            await db.commit()
            return d.id
    return run(go())


def standings(run, sla_id):
    async def go():
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(select(SlaStatus).where(
                SlaStatus.sla_id == sla_id, SlaStatus.period_start == PS))).scalars().all()
            return {(r.device_id, r.target): r for r in rows}
    return run(go())


def open_sla_alarms(run):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ActiveAlert).where(
                ActiveAlert.source == "sla", ActiveAlert.resolved_at.is_(None)
            ).order_by(ActiveAlert.id))).scalars().all()
    return run(go())


def test_breach_raises_one_alarm_and_the_summary_counts_it(run, estate):
    sid = sla(run, availability_target_pct=99.9)
    stats = run(service.evaluate_all(now=NOW))
    assert stats["slas"] == 1 and stats["raised"] == 1
    st = standings(run, sid)
    core = st[(estate.core, "availability")]
    assert core.state == "breached" and core.bad_seconds == pytest.approx(7200)
    period_s = (PE - PS).total_seconds()
    assert core.budget_seconds == pytest.approx(0.001 * period_s)
    assert st[(estate.edge, "availability")].state == "ok"
    summary = st[(None, "availability")]
    assert summary.state == "breached" and summary.detail["breached"] == 1
    [a] = open_sla_alarms(run)
    assert a.device_id == estate.core and a.severity == "major"
    assert a.message.startswith("SLA breached — Core availability: core availability")
    # Evaluated again: nothing new, the same alarm stays.
    assert run(service.evaluate_all(now=NOW))["raised"] == 0
    assert len(open_sla_alarms(run)) == 1 and open_sla_alarms(run)[0].count == 1


def test_early_warning_then_clear_when_the_definition_goes(run, estate):
    # 99 % of a month allows ~7.3 h; 2 h is ~27 %.
    sid = sla(run, availability_target_pct=99.0, warning_budget_pct=20)
    run(service.evaluate_all(now=NOW))
    [a] = open_sla_alarms(run)
    assert a.severity == "warning" and "SLA at risk" in a.message

    async def drop():
        async with AsyncSessionLocal() as db:
            await db.delete(await db.get(SlaDefinition, sid))
            await db.commit()
    run(drop())
    run(service.evaluate_all(now=NOW))
    assert open_sla_alarms(run) == []


def test_maintenance_and_business_hours_are_left_out(run, estate):
    async def window():
        async with AsyncSessionLocal() as db:
            db.add(MaintenanceOccurrence(
                name="planned", starts_at=estate.down_at - timedelta(minutes=5),
                ends_at=estate.down_at + timedelta(hours=2, minutes=5), scope_type="device",
                scope_ids=[estate.core], suppress_polling=True, suppress_alarms=True,
                pause_sla=True))
            await db.commit()
    run(window())
    maint.CACHE.invalidate()
    sid = sla(run, availability_target_pct=99.99)
    run(service.evaluate_all(now=NOW))
    core = standings(run, sid)[(estate.core, "availability")]
    assert core.state == "ok" and core.bad_seconds == 0
    assert core.excluded_seconds == pytest.approx(2 * 3600 + 600)
    assert open_sla_alarms(run) == []

    # Business hours only: whether the outage counts depends on when it fell.
    sid2 = sla(run, name="Office hours", availability_target_pct=50.0, calendar="business",
               business_days=[0, 1, 2, 3, 4, 5, 6], business_start=time(0, 0),
               business_end=time(0, 1))
    run(service.evaluate_all(now=NOW))
    st = standings(run, sid2)[(estate.core, "availability")]
    assert st.measured_seconds <= 60 * ((NOW - PS).days + 1)


def test_suppressed_alarms_play_no_part(run, estate):
    """Decision 20: figures come from reachability, never alarm rows."""
    async def noise():
        async with AsyncSessionLocal() as db:
            db.add(ActiveAlert(device_id=estate.edge, message="hidden", severity="critical",
                               source="availability", state="suppressed", suppressed_by="rule:1",
                               triggered_at=NOW - timedelta(hours=2),
                               dedup_key="availability:x:unreachable:"))
            await db.commit()
    run(noise())
    sid = sla(run, availability_target_pct=99.9)
    run(service.evaluate_all(now=NOW))
    assert standings(run, sid)[(estate.edge, "availability")].bad_seconds == 0


def test_performance_targets_count_intervals_worst_object_first(run, estate):
    async def seed():
        async with AsyncSessionLocal() as db:
            start = PS + timedelta(hours=1)
            for i in range(20):
                b = start + timedelta(minutes=5 * i)
                # Gi0/2 is the worst: over 80 % in 6 of the 20 intervals.
                for iface, v in (("Gi0/1", 30.0), ("Gi0/2", 95.0 if i < 6 else 40.0)):
                    db.add(MetricRollup5m(bucket=b, device_id=estate.core,
                                          metric_name="if_in_util_pct", label_hash=iface,
                                          labels={"interface": iface}, samples=5, avg=v, min=v,
                                          max=v, last=v, last_at=b))
            await db.commit()
    run(seed())
    sid = sla(run, targets=[{"metric_name": "if_in_util_pct", "comparator": "<=",
                             "target_value": 80, "required_pct": 99.99}])
    run(service.evaluate_all(now=NOW))
    st = standings(run, sid)[(estate.core, "if_in_util_pct")]
    assert st.detail["intervals"] == 20 and st.detail["intervals_missed"] == 6
    assert st.compliance_pct == pytest.approx(70.0)
    assert st.bad_seconds == 1800 and st.state == "breached"
    assert standings(run, sid)[(estate.edge, "if_in_util_pct")].state == "no_data"
    [a] = open_sla_alarms(run)
    assert "Interface utilisation in" in a.message and "70.0% of intervals" in a.message


def test_the_previous_period_is_closed_once(run, estate):
    sid = sla(run, availability_target_pct=99.9)
    run(service.evaluate_all(now=NOW))

    async def prev_rows():
        async with AsyncSessionLocal() as db:
            p0, _ = previous_period("month", NOW)
            return (await db.execute(select(SlaStatus).where(
                SlaStatus.sla_id == sid, SlaStatus.period_start == p0))).scalars().all()
    rows = run(prev_rows())
    # Both devices were up from the last hour of the previous month.
    assert {r.state for r in rows if r.device_id} == {"ok"}


# ── API ────────────────────────────────────────────────────────────────────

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


@pytest.fixture
def no_redis(monkeypatch):
    async def none():
        return None
    monkeypatch.setattr(routes, "_redis", none)


def test_api_crud_evaluate_and_read(run, estate, no_redis, events):
    body = {"name": "Critical 99.9", "scope_type": "critical", "availability_target_pct": 99.9,
            "targets": [{"metric_name": "ping_rtt_ms", "comparator": "<=", "target_value": 50,
                         "required_pct": 95}]}
    assert call(run, estate.op, "POST", "/sla", body)[0] == 403
    assert call(run, estate.admin, "POST", "/sla", {**body, "availability_target_pct": None,
                                                     "targets": []})[0] == 422
    assert call(run, estate.admin, "POST", "/sla", {**body, "scope_type": "group"})[0] == 422
    code, d = call(run, estate.admin, "POST", "/sla", body)
    assert code == 201 and d["scope_label"] == "Critical devices"
    assert call(run, estate.admin, "POST", "/sla", body)[0] == 409
    code, stats = call(run, estate.admin, "POST", f"/sla/{d['id']}/evaluate")
    assert code == 200 and stats["slas"] == 1
    code, rows = call(run, estate.op, "GET", f"/sla/{d['id']}/status?target=availability")
    assert code == 200 and [(r["device_label"], r["state"]) for r in rows] == [("core", "breached")]
    code, full = call(run, estate.op, "GET", f"/sla/{d['id']}")
    assert {s["target"] for s in full["summary"]} == {"availability", "ping_rtt_ms"}
    code, mine = call(run, estate.op, "GET", f"/sla/device/{estate.core}")
    assert [m["name"] for m in mine] == ["Critical 99.9"]
    assert call(run, estate.op, "GET", f"/sla/device/{estate.edge}")[1] == []
    code, d2 = call(run, estate.admin, "PUT", f"/sla/{d['id']}", {**body, "targets": []})
    assert code == 200 and d2["targets"] == []
    assert call(run, estate.admin, "DELETE", f"/sla/{d['id']}")[0] == 204
    assert {"sla_definition", "sla_target"} <= {e.object_type for e in events()}

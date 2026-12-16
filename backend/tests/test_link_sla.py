"""Primary/secondary link SLA (Task 3.3, RFP #21): interface state history,
combined vs per-link downtime, the all-links-down alarm, ISP SLA breaches,
the API and the report section."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.api.deps import get_current_user
from app.api.routes import links as routes
from app.collection.snmp_helpers import _m
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.active_alert import ActiveAlert
from app.models.availability import DeviceStateChange, PollerRun
from app.models.device import Device
from app.models.sla import InterfaceStateChange, LinkGroup, LinkGroupMember
from app.models.user import User
from app.sla import links
from app.sla.interface_state import InterfaceStateTracker, state_of

NOW = datetime.now(timezone.utc).replace(microsecond=0)
T0 = NOW - timedelta(hours=10)


def h(x):
    return T0 + timedelta(hours=x)


# ── Pure arithmetic ────────────────────────────────────────────────────────

M1 = SimpleNamespace(id=1, device_id=10, interface="Gi0/0", role="primary")
M2 = SimpleNamespace(id=2, device_id=20, interface="Gi0/1", role="secondary")


def test_combined_is_only_when_every_link_is_down():
    dev = {10: [(h(0), "up")], 20: [(h(0), "up")]}
    ifc = {(10, "Gi0/0"): [(h(0), "up"), (h(1), "down"), (h(2), "up")],
           (20, "Gi0/1"): [(h(0), "up"), (h(1.5), "down"), (h(3), "up")]}
    f = links.measure([M1, M2], dev, ifc, [], {}, h(0), h(4))
    assert f["members"][1]["down_seconds"] == 3600
    assert f["members"][2]["down_seconds"] == 5400
    assert f["combined"]["down_seconds"] == 1800
    assert f["combined"]["outages"] == 1
    assert f["combined"]["outage_log"][0]["from"] == h(1.5)
    assert f["combined"]["availability_pct"] == pytest.approx(100 * (4 * 3600 - 1800) / (4 * 3600))


def test_device_down_takes_its_link_down_dormant_is_up_unknown_is_excluded():
    dev = {10: [(h(0), "up"), (h(1), "down"), (h(2), "up")], 20: [(h(0), "up")]}
    ifc = {(10, "Gi0/0"): [(h(0), "up")],
           (20, "Gi0/1"): [(h(0), "dormant"), (h(1.5), "down"), (h(1.75), "testing"),
                           (h(3), "up")]}
    f = links.measure([M1, M2], dev, ifc, [], {}, h(0), h(4))
    assert f["members"][1]["down_seconds"] == 3600            # device unreachable
    assert f["members"][2]["down_seconds"] == 900
    assert f["members"][2]["excluded_seconds"] == 1.25 * 3600  # testing: no evidence
    # Both down 1:30–1:45; 1:45–2:00 primary down, secondary unknown: excluded.
    assert f["combined"]["down_seconds"] == 900
    assert f["combined"]["excluded_seconds"] == 900


def test_gaps_and_maintenance_are_left_out():
    dev = {10: [(h(0), "up")], 20: [(h(0), "up")]}
    ifc = {(10, "Gi0/0"): [(h(0), "up"), (h(1), "down"), (h(3), "up")],
           (20, "Gi0/1"): [(h(0), "up"), (h(1), "down"), (h(3), "up")]}
    gaps = [(h(1), h(1.5))]
    pauses = {10: [(h(2), h(3))]}
    f = links.measure([M1, M2], dev, ifc, gaps, pauses, h(0), h(4))
    assert f["members"][1]["down_seconds"] == 1800
    assert f["members"][1]["maintenance_seconds"] == 3600
    assert f["members"][2]["down_seconds"] == 5400
    assert f["combined"]["down_seconds"] == 1800              # 1:30–2:00 only
    assert f["combined"]["maintenance_seconds"] == 3600


def test_tracker_records_transitions_only():
    t = InterfaceStateTracker()
    t.last = {}
    rows = [_m(h(0), 1, "if_oper_status", 1, {"interface": "Gi0/0"}),
            _m(h(0), 1, "if_in_bytes", 5, {"interface": "Gi0/0"})]
    assert [r["state"] for r in t.changes(rows)] == ["up"]
    assert t.changes([_m(h(1), 1, "if_oper_status", 1, {"interface": "Gi0/0"})]) == []
    [c] = t.changes([_m(h(2), 1, "if_oper_status", 7, {"interface": "Gi0/0"})])
    assert (c["state"], c["previous_state"], c["oper_status"]) == ("lowerLayerDown", "up", 7)
    assert state_of("x") == "unknown" and state_of(5) == "dormant"


# ── Against the database ───────────────────────────────────────────────────

@pytest.fixture
def site(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="lk-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="lk-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            r1 = Device(ip_address="10.6.0.1", hostname="ce-1", status="up")
            r2 = Device(ip_address="10.6.0.2", hostname="ce-2", status="up")
            db.add_all([admin, op, r1, r2])
            await db.flush()
            db.add(PollerRun(started_at=T0 - timedelta(hours=1), last_seen_at=NOW))
            db.add_all([DeviceStateChange(device_id=r1.id, state="up", changed_at=T0),
                        DeviceStateChange(device_id=r2.id, state="up", changed_at=T0)])
            g = LinkGroup(name="Mumbai branch WAN", site="Mumbai", combined_target_pct=99.9)
            g.members = [
                LinkGroupMember(device_id=r1.id, interface="Gi0/0", role="primary",
                                isp_name="Airtel", circuit_id="AIR-001", target_pct=99.5, position=0),
                LinkGroupMember(device_id=r2.id, interface="Gi0/1", role="secondary",
                                isp_name="Jio", circuit_id="JIO-77", target_pct=99.0, position=1),
            ]
            db.add(g)
            await db.commit()
            for o in (admin, op, r1, r2, g):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, r1=r1.id, r2=r2.id, group=g.id)
    return run(go())


def iface(run, dev, name, *changes):
    async def go():
        async with AsyncSessionLocal() as db:
            prev = None
            for at, st in changes:
                db.add(InterfaceStateChange(device_id=dev, interface=name, state=st,
                                            previous_state=prev, changed_at=at))
                prev = st
            await db.commit()
    run(go())


def link_alarms(run):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ActiveAlert).where(
                ActiveAlert.source == "link").order_by(ActiveAlert.id))).scalars().all()
    return run(go())


def test_tracker_writes_history_and_survives_a_restart(run, site):
    t = InterfaceStateTracker()
    run(t.observe([_m(h(0), site.r1, "if_oper_status", 1, {"interface": "Gi0/0"})]))
    run(t.observe([_m(h(1), site.r1, "if_oper_status", 2, {"interface": "Gi0/0"})]))
    fresh = InterfaceStateTracker()
    assert run(fresh.observe([_m(h(2), site.r1, "if_oper_status", 2,
                                 {"interface": "Gi0/0"})])) == []

    async def rows():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(InterfaceStateChange.state).order_by(
                InterfaceStateChange.changed_at))).scalars().all()
    assert run(rows()) == ["up", "down"]


def test_all_links_down_alarm_raises_and_clears(run, site):
    iface(run, site.r1, "Gi0/0", (h(0), "up"), (h(9), "down"))
    iface(run, site.r2, "Gi0/1", (h(0), "up"))
    run(links.reconcile_all_down())
    assert link_alarms(run) == []
    iface(run, site.r2, "Gi0/1", (h(9.5), "down"))
    run(links.reconcile_all_down())
    [a] = link_alarms(run)
    assert a.severity == "critical" and a.device_id == site.r1
    assert a.message.startswith("All links down at Mumbai:")
    run(links.reconcile_all_down())
    assert len(link_alarms(run)) == 1 and link_alarms(run)[0].count == 1
    iface(run, site.r2, "Gi0/1", (h(9.75), "up"))
    run(links.reconcile_all_down())
    [a] = link_alarms(run)
    assert a.resolved_at is not None and a.clear_message == "Connectivity restored at Mumbai"


def test_isp_sla_breach_is_raised_per_link(run, site):
    # Primary down three hours of a (short so far) period: past 99.5 % of a month? Only if
    # the month allows less than three hours: 0.5 % of 28–31 days is ~3.4–3.7 h, so make it 5 h.
    iface(run, site.r1, "Gi0/0", (h(0), "up"), (h(1), "down"), (h(6), "up"))
    iface(run, site.r2, "Gi0/1", (h(0), "up"))
    from app.sla.calendar import period_bounds
    ps, _ = period_bounds("month", NOW)
    if h(1) < ps:
        pytest.skip("the outage would straddle the start of the month")
    stats = run(links.evaluate_sla())
    assert stats["groups"] == 1
    alarms = [a for a in link_alarms(run) if a.resolved_at is None]
    assert len(alarms) == 1
    assert alarms[0].device_id == site.r1 and alarms[0].severity == "major"
    assert "ISP SLA Airtel AIR-001" in alarms[0].message and "breached" in alarms[0].message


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


def test_api_figures_crud_and_audit(run, site, events):
    iface(run, site.r1, "Gi0/0", (h(0), "up"), (h(2), "down"), (h(3), "up"))
    iface(run, site.r2, "Gi0/1", (h(0), "up"), (h(2.5), "down"), (h(4), "up"))
    code, g = call(run, site.op, "GET",
                   f"/link-groups/{site.group}?start={h(0).isoformat()}&end={h(5).isoformat()}"
                   .replace("+", "%2B"))
    assert code == 200, g
    assert g["current_state"] == "up"
    comb = g["period_figures"]["combined"]
    assert comb["down_seconds"] == 1800
    per = g["period_figures"]["members"]
    assert sorted(v["down_seconds"] for v in per.values()) == [3600, 5400]
    code, ifs = call(run, site.op, "GET", f"/link-groups/interfaces?device_id={site.r1}")
    assert ifs == [{"interface": "Gi0/0", "state": "up"}]

    body = {"name": "Pune WAN", "members": [
        {"device_id": site.r1, "interface": "Gi0/2", "role": "primary", "isp_name": "Tata"},
        {"device_id": site.r2, "interface": "Gi0/3", "role": "backup"}]}
    assert call(run, site.op, "POST", "/link-groups",
                {**body, "members": body["members"][:1]})[0] == 422
    assert call(run, site.op, "POST", "/link-groups",
                {**body, "members": [{**m, "role": "secondary"} for m in body["members"]]})[0] == 422
    code, new = call(run, site.op, "POST", "/link-groups", body)
    assert code == 201 and [m["role"] for m in new["members"]] == ["primary", "backup"]
    code, upd = call(run, site.op, "PUT", f"/link-groups/{new['id']}",
                     {**body, "members": list(reversed(body["members"]))})
    assert code == 200 and [m["interface"] for m in upd["members"]] == ["Gi0/3", "Gi0/2"]
    assert call(run, site.op, "DELETE", f"/link-groups/{new['id']}")[0] == 204
    assert {"link_group", "link_member"} <= {e.object_type for e in events()}


def test_report_section_lists_combined_and_per_isp(run, site):
    from app.reports.data import _gather_link_sla
    iface(run, site.r1, "Gi0/0", (h(0), "up"), (h(2), "down"), (h(3), "up"))
    iface(run, site.r2, "Gi0/1", (h(0), "up"), (h(2.5), "down"), (h(4), "up"))

    async def go(ids):
        async with AsyncSessionLocal() as db:
            return await _gather_link_sla(db, h(0), h(5), ids)
    out = run(go({site.r1, site.r2}))
    [g] = out["groups"]
    assert g["combined_down_seconds"] == 1800 and g["combined_met"] is False
    assert [(m["isp"], m["down_seconds"], m["met"]) for m in g["members"]] == [
        ("Airtel", 3600, False), ("Jio", 5400, False)]
    # A report that does not cover both routers leaves the group out.
    assert run(go({site.r1}))["groups"] == []

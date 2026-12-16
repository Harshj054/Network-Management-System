"""Rule engine (Task 4.1, RFP #12 a–g): scope and device filters, metric and
alarm-state conditions, min/max/avg windows, N-of-M counters, custom
messages, severity mapping, aggregation links, preview and the API."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.alarms.contract import Severity, label_hash
from app.api.deps import get_current_user
from app.api.routes import rules as routes
from app.core import realtime
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.active_alert import ActiveAlert
from app.models.device import Device
from app.models.metric import Metric
from app.models.rule_engine import Rule, RuleState
from app.models.sla import LinkGroup, LinkGroupMember
from app.models.user import User
from app.rules import condition as C
from app.rules import engine

T0 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)


def t(minutes):
    return T0 + timedelta(minutes=minutes)


@pytest.fixture
def pubs(monkeypatch):
    seen = []

    async def publish(redis, ev):
        seen.append(ev)
        return True
    monkeypatch.setattr(realtime, "publish", publish)
    return seen


@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="r-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="r-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            a = Device(ip_address="10.7.0.1", hostname="rtr-a", vendor="Cisco", status="up",
                       device_type="router", attributes={"site": "MUM"})
            b = Device(ip_address="10.7.1.1", hostname="sw-b", vendor="Juniper", status="up",
                       device_type="switch", attributes={"site": "DEL"})
            db.add_all([admin, op, a, b])
            await db.commit()
            for o in (admin, op, a, b):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, a=a.id, b=b.id)
    return run(go())


def samples(run, device_id, metric, values, labels=None):
    """[(minute, value)] as raw samples."""
    async def go():
        async with AsyncSessionLocal() as db:
            for m, v in values:
                db.add(Metric(timestamp=t(m), device_id=device_id, metric_name=metric,
                              label_hash=label_hash(labels or {}), metric_value=v,
                              labels=labels or {}))
            await db.commit()
    run(go())


def make_rule(run, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            r = Rule(name=kw.pop("name", "cpu hot"), condition=C.validate(kw.pop("condition")),
                     **kw)
            db.add(r)
            await db.commit()
            return r.id
    return run(go())


def evaluate(run, rule_id, at):
    async def go():
        async with AsyncSessionLocal() as db:
            r = await db.get(Rule, rule_id)
            s = await engine.evaluate_rule(db, r, at=at)
            await db.commit()
            return s
    return run(go())


def open_alarms(run, source="engine"):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ActiveAlert).where(
                ActiveAlert.source == source).order_by(ActiveAlert.id))).scalars().all()
    return run(go())


CPU = {"kind": "metric", "metric": "cpu_utilization", "aggregate": "avg", "window_s": 300,
       "op": ">", "value": 80}


# ── Pure parts ─────────────────────────────────────────────────────────────

def test_condition_validation_and_severity_map():
    c = C.validate(CPU)
    assert c["version"] == 1 and c["combine"] == "each"
    assert C.describe(c) == "avg cpu_utilization over 5 min > 80"
    for bad in ({**CPU, "op": "=~"}, {**CPU, "aggregate": "median"}, {**CPU, "window_s": 10},
                {"kind": "alarm", "op": ">", "value": 1, "sources": ["engine"]},
                {**CPU, "version": 2}, {"kind": "x", "op": ">", "value": 1}):
        with pytest.raises(C.ConditionError):
            C.validate(bad)
    assert C.SEVERITY_MAP == {"error": Severity.MAJOR, "warning": Severity.WARNING,
                              "info": Severity.INFO}


def test_device_filters_on_fields_attributes_and_subnets():
    dev = SimpleNamespace(vendor="Cisco", device_type="router", ip_address="10.7.0.1",
                          attributes={"site": "MUM"}, location=None, is_critical=False)
    f = C.validate_filters([{"field": "vendor", "op": "eq", "value": "cisco"},
                            {"field": "attributes.site", "op": "in", "value": "MUM, PUN"},
                            {"field": "ip_address", "op": "in_subnet", "value": "10.7.0.0/24"}])
    assert C.device_matches(dev, f)
    assert not C.device_matches(dev, [{"field": "location", "op": "exists", "value": None}])
    assert not C.device_matches(dev, [{"field": "ip_address", "op": "in_subnet",
                                       "value": "10.8.0.0/16"}])
    with pytest.raises(C.ConditionError):
        C.validate_filters([{"field": "hashed_password", "op": "eq", "value": "x"}])


def test_messages_substitute_names_only():
    out = C.render("{rule} on {device}: {value} {device.__class__} {nope}",
                   {"rule": "R", "device": "core", "value": 91.256}, C.DEFAULT_RAISE)
    assert out == "R on core: 91.26 {device.__class__} {nope}"


# ── Evaluation ─────────────────────────────────────────────────────────────

def test_n_of_m_raises_with_custom_message_and_clears(run, estate, pubs):
    rid = make_rule(run, condition=CPU, repeat_n=2, repeat_m=3, severity="error",
                    device_filter=[{"field": "vendor", "op": "eq", "value": "Cisco"}],
                    raise_message="{device} CPU {value}% ({hits}/{of})",
                    clear_message="{device} CPU calm at {value}%")
    samples(run, estate.a, "cpu_utilization", [(0, 90), (1, 95)])
    samples(run, estate.b, "cpu_utilization", [(0, 99), (1, 99)])      # filtered out
    assert evaluate(run, rid, t(2))["raised"] == 0                      # 1 of 3
    samples(run, estate.a, "cpu_utilization", [(6, 85)])
    assert evaluate(run, rid, t(7))["raised"] == 1                      # 2 of 3
    [a] = open_alarms(run)
    assert (a.device_id, a.severity, a.resolved_at) == (estate.a, "major", None)
    assert a.message == "rtr-a CPU 85% (2/3)"
    assert a.dedup_key.startswith(f"engine:{estate.a}:rule:{rid}:")
    samples(run, estate.a, "cpu_utilization", [(12, 10)])
    assert evaluate(run, rid, t(13))["cleared"] == 0                    # still 2 of 3 (1,1,0)
    samples(run, estate.a, "cpu_utilization", [(18, 10)])
    assert evaluate(run, rid, t(19))["cleared"] == 1                    # 1 of 3
    [a] = open_alarms(run)
    assert a.resolved_at is not None and a.clear_message == "rtr-a CPU calm at 10%"
    assert [e.state for e in pubs if isinstance(e, realtime.RuleEvent)] == ["firing", "cleared"]


def test_min_max_avg_and_last_over_the_window(run, estate):
    samples(run, estate.a, "ping_rtt_ms", [(0, 5), (1, 50), (2, 20)])
    out = {}
    for agg in ("min", "max", "avg", "last"):
        cond = C.validate({"kind": "metric", "metric": "ping_rtt_ms", "aggregate": agg,
                           "window_s": 300, "op": ">", "value": 0})
        rule = SimpleNamespace(scope_type="device", scope_id=estate.a, device_filter=[])

        async def go():
            async with AsyncSessionLocal() as db:
                _, objs = await engine.measure(db, rule, cond, t(3))
                return objs[0].value
        out[agg] = run(go())
    assert out == {"min": 5, "max": 50, "avg": 25, "last": 20}


def test_alarm_state_condition_counts_open_threshold_alarms(run, estate):
    async def seed():
        async with AsyncSessionLocal() as db:
            for sev, metric in (("major", "cpu_utilization"), ("warning", "memory_utilization"),
                                ("critical", "storage_used_pct")):
                db.add(ActiveAlert(device_id=estate.b, source="threshold", severity=sev,
                                   message=metric, metric_name=metric, state="active",
                                   dedup_key=f"threshold:{estate.b}:{metric}:"))
            await db.commit()
    run(seed())
    rid = make_rule(run, name="many", severity="warning", condition={
        "kind": "alarm", "sources": ["threshold"], "min_severity": "major", "op": ">=",
        "value": 2})
    assert evaluate(run, rid, t(0))["raised"] == 1
    [a] = open_alarms(run)
    assert a.device_id == estate.b and a.value == 2.0 and a.severity == "warning"


def test_info_rules_never_raise_an_alarm(run, estate, pubs):
    rid = make_rule(run, condition=CPU, severity="info")
    samples(run, estate.a, "cpu_utilization", [(0, 99)])
    assert evaluate(run, rid, t(1))["raised"] == 1
    assert open_alarms(run) == []
    assert pubs[-1].state == "firing" and pubs[-1].severity == "info"


def test_aggregation_link_combines_member_circuits(run, estate):
    async def seed():
        async with AsyncSessionLocal() as db:
            g = LinkGroup(name="MUM uplinks")
            db.add(g)
            await db.flush()
            db.add_all([LinkGroupMember(link_group_id=g.id, device_id=estate.a, interface="Gi0/0"),
                        LinkGroupMember(link_group_id=g.id, device_id=estate.a, interface="Gi0/1",
                                        role="secondary", position=1)])
            await db.commit()
            return g.id
    gid = run(seed())
    for ifc, v in (("Gi0/0", 600), ("Gi0/1", 500), ("Gi0/9", 9999)):   # Gi0/9 not a member
        samples(run, estate.a, "if_in_mbps", [(0, v)], {"interface": ifc})
    rid = make_rule(run, name="agg", scope_type="link_group", scope_id=gid, severity="error",
                    condition={**CPU, "metric": "if_in_mbps", "combine": "sum", "value": 1000})
    assert evaluate(run, rid, t(1))["raised"] == 1
    [a] = open_alarms(run)
    assert a.device_id is None and a.labels == {"link_group": str(gid)} and a.value == 1100
    assert "link group MUM uplinks" in a.message


def test_a_device_leaving_scope_clears_its_alarm(run, estate):
    rid = make_rule(run, condition=CPU, device_filter=[
        {"field": "attributes.site", "op": "eq", "value": "MUM"}])
    samples(run, estate.a, "cpu_utilization", [(0, 99)])
    assert evaluate(run, rid, t(1))["raised"] == 1

    async def move():
        async with AsyncSessionLocal() as db:
            d = await db.get(Device, estate.a)
            d.attributes = {"site": "PUN"}
            await db.commit()
    run(move())
    assert evaluate(run, rid, t(2))["cleared"] == 1
    assert open_alarms(run)[0].clear_message == "No longer in the rule's scope"

    async def states():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(RuleState))).scalars().all()
    assert run(states()) == []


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
    monkeypatch.setattr(routes, "redis_client", none)


def test_api_preview_crud_and_delete_clears(run, estate, no_redis, pubs):
    recent = (datetime.now(timezone.utc) - T0).total_seconds() / 60 - 1
    samples(run, estate.a, "cpu_utilization", [(recent, 91)])
    samples(run, estate.b, "cpu_utilization", [(recent, 40)])
    body = {"name": "CPU", "condition": CPU, "severity": "error", "repeat_n": 1, "repeat_m": 1,
            "device_filter": [{"field": "device_type", "op": "in", "value": ["router", "switch"]}]}
    code, prev = call(run, estate.op, "POST", "/rules/preview", body)
    assert code == 200 and prev["device_count"] == 2 and prev["breaching"] == 1
    assert prev["objects"][0]["device_id"] == estate.a and prev["severity"] == "major"
    assert call(run, estate.op, "POST", "/rules", body)[0] == 403
    assert call(run, estate.admin, "POST", "/rules", {**body, "repeat_n": 3,
                                                       "repeat_m": 2})[0] == 422
    assert call(run, estate.admin, "POST", "/rules", {**body, "condition": {
        **CPU, "aggregate": "p95"}})[0] == 422
    code, made = call(run, estate.admin, "POST", "/rules", body)
    assert code == 201 and made["condition_text"] == "avg cpu_utilization over 5 min > 80"
    assert call(run, estate.admin, "POST", "/rules", body)[0] == 409
    code, stats = call(run, estate.admin, "POST", f"/rules/{made['id']}/evaluate")
    assert stats["raised"] == 1
    code, st = call(run, estate.op, "GET", f"/rules/{made['id']}/state")
    assert [s["firing"] for s in st] == [True, False]
    assert call(run, estate.admin, "DELETE", f"/rules/{made['id']}")[0] == 204
    assert open_alarms(run)[0].clear_message == "Rule deleted"

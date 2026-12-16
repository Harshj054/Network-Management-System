"""Thresholds API: permissions per scope, validation, upsert, in-use delete,
bulk, effective view, preview and the audit trail (Task 2.2)."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.api.deps import get_current_user
from app.api.routes import subnet_groups as groups
from app.api.routes import thresholds as routes
from app.collection.snmp_helpers import _m
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.metric import Metric
from app.models.user import User
from app.schemas.subnet_group import EntryIn, GrantAccess, GroupCreate

CPU = {
    "name": "Strict CPU", "metric_name": "cpu_utilization", "polarity": "rising",
    "levels": [{"severity": "critical", "set_value": 90, "reset_value": 85},
               {"severity": "warning", "set_value": 80, "reset_value": 70}],
}


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(routes, "notify_config_changed", nothing)


@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="th-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            operator = User(username="th-op", role="operator", is_active=True,
                            hashed_password=hash_password("Oper-pass-1"))
            mine = Device(ip_address="10.1.0.1", hostname="core-sw", status="up")
            other = Device(ip_address="10.2.0.1", hostname="edge", status="up")
            db.add_all([admin, operator, mine, other])
            await db.commit()
            for o in (admin, operator, mine, other):
                await db.refresh(o)
            group = await groups.create_group(
                GroupCreate(name="Branch A", entries=[EntryIn(value="10.1.0.0/24")],
                            default_password="Temp-pass-1"), db=db, user=admin)
            await groups.grant_access(group.id, GrantAccess(
                username="limited-op", role="operator", access_level="operate"), db=db, _=admin)
            limited = (await db.execute(select(User).where(User.username == "limited-op"))).scalar_one()
            return {"admin": admin, "operator": operator, "limited": limited,
                    "mine": mine.id, "other": other.id, "group": group.id}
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


def test_catalog_lists_ping_and_interface_rates(run, estate):
    code, body = call(run, estate["operator"], "GET", "/thresholds/catalog")
    metrics = {m["metric"]: m for m in body["metrics"]}
    assert code == 200
    assert {"ping_rtt_ms", "ping_loss_pct", "if_in_util_pct", "storage_used_pct"} <= set(metrics)
    assert metrics["if_in_util_pct"]["label_kind"] == "interface"
    assert "{device}" not in body["placeholders"] and "device" in body["placeholders"]


def test_profile_crud_validation_and_audit(run, estate, events):
    admin = estate["admin"]
    assert call(run, estate["operator"], "POST", "/thresholds/profiles", CPU)[0] == 403
    bad = {**CPU, "levels": [{"severity": "warning", "set_value": 80, "reset_value": 85}]}
    code, body = call(run, admin, "POST", "/thresholds/profiles", bad)
    assert code == 422 and "reset point" in str(body)
    assert call(run, admin, "POST", "/thresholds/profiles", {**CPU, "metric_name": "nope"})[0] == 422
    code, prof = call(run, admin, "POST", "/thresholds/profiles", CPU)
    assert code == 201 and [l["severity"] for l in prof["levels"]] == ["critical", "warning"]
    assert call(run, admin, "POST", "/thresholds/profiles", CPU)[0] == 409
    code, prof = call(run, admin, "PUT", f"/thresholds/profiles/{prof['id']}",
                      {**CPU, "levels": [{"severity": "major", "set_value": 95, "reset_value": 90}]})
    assert code == 200 and [l["severity"] for l in prof["levels"]] == ["major"]
    types = {e.object_type for e in events()}
    assert {"threshold_profile", "threshold_level"} <= types


def test_binding_permissions_upsert_and_in_use_delete(run, estate):
    admin, op, limited = estate["admin"], estate["operator"], estate["limited"]
    _, prof = call(run, admin, "POST", "/thresholds/profiles", CPU)
    glob = {"scope_type": "global", "metric_name": "cpu_utilization", "profile_id": prof["id"]}
    assert call(run, op, "POST", "/thresholds/bindings", glob)[0] == 403
    code, b = call(run, admin, "POST", "/thresholds/bindings", glob)
    assert code == 201 and b["scope_label"] == "Global" and b["profile_name"] == "Strict CPU"
    assert call(run, admin, "POST", "/thresholds/bindings", glob)[0] == 200   # upsert
    # Operators may override devices they can change, not others.
    dev = {"scope_type": "device", "scope_id": estate["mine"], "metric_name": "cpu_utilization",
           "mode": "disable"}
    assert call(run, op, "POST", "/thresholds/bindings", dev)[0] == 201
    assert call(run, limited, "POST", "/thresholds/bindings",
                {**dev, "scope_id": estate["other"]})[0] in (403, 404)
    # A target only on per-object metrics, only on devices.
    assert call(run, admin, "POST", "/thresholds/bindings",
                {**dev, "target": "Gi0/1"})[0] == 422
    assert call(run, admin, "POST", "/thresholds/bindings",
                {"scope_type": "group", "scope_id": estate["group"], "metric_name": "if_in_util_pct",
                 "target": "Gi0/1", "mode": "disable"})[0] == 422
    # Profile for another metric.
    assert call(run, admin, "POST", "/thresholds/bindings",
                {"scope_type": "global", "metric_name": "memory_utilization",
                 "profile_id": prof["id"]})[0] == 422
    code, body = call(run, admin, "DELETE", f"/thresholds/profiles/{prof['id']}")
    assert code == 409 and body["detail"]["used_by"] == ["Global (CPU utilisation)"]


def test_bulk_dont_alarm_on_interfaces_and_reset(run, estate):
    op = estate["operator"]
    body = {"device_ids": [estate["mine"]], "targets": ["Gi0/1", "Gi0/2"],
            "metric_name": "if_in_util_pct", "mode": "disable"}
    assert call(run, op, "POST", "/thresholds/bindings/bulk", body)[1] == {"changed": 2}
    code, rows = call(run, op, "GET", f"/thresholds/bindings?scope_type=device&scope_id={estate['mine']}")
    assert sorted(r["target"] for r in rows) == ["Gi0/1", "Gi0/2"]
    assert call(run, op, "POST", "/thresholds/bindings/bulk", {**body, "reset": True})[1] == {"changed": 2}
    assert call(run, op, "POST", "/thresholds/bindings/bulk",
                {**body, "metric_name": "cpu_utilization"})[0] == 422


def test_effective_view_and_preview(run, estate):
    admin = estate["admin"]
    _, prof = call(run, admin, "POST", "/thresholds/profiles", CPU)
    call(run, admin, "POST", "/thresholds/bindings",
         {"scope_type": "group", "scope_id": estate["group"], "metric_name": "cpu_utilization",
          "profile_id": prof["id"]})
    now = datetime.now(timezone.utc)

    async def seed():
        async with AsyncSessionLocal() as db:
            for i, v in enumerate((50, 85, 92, 60)):
                db.add(Metric(**_m(now - timedelta(minutes=40 - 10 * i), estate["mine"],
                                   "cpu_utilization", v)))
            db.add(Metric(**_m(now - timedelta(minutes=5), estate["mine"], "storage_used_pct", 40,
                               {"mount": "/var"})))
            await db.commit()
    run(seed())
    code, body = call(run, admin, "GET", f"/thresholds/effective?device_id={estate['mine']}")
    assert code == 200
    cpu = next(m for m in body["metrics"] if m["metric"] == "cpu_utilization")
    assert cpu["profile_name"] == "Strict CPU" and cpu["source"]["label"] == "Group: Branch A"
    assert cpu["value"] == 60
    disk = next(m for m in body["metrics"] if m["metric"] == "storage_used_pct")
    assert [o["target"] for o in disk["objects"]] == ["/var"]
    assert disk["objects"][0]["off_reason"] == "none"

    code, pv = call(run, admin, "POST", "/thresholds/preview",
                    {"device_id": estate["mine"], "profile": CPU, "hours": 2})
    assert code == 200, pv
    assert pv["raised"] == 1 and [e["kind"] for e in pv["events"]][:1] == ["set"]
    assert call(run, estate["operator"], "POST", "/thresholds/preview",
                {"device_id": estate["mine"], "profile_id": prof["id"]})[0] == 403

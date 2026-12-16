"""Alerts API (Task 2.1): filters, acknowledge vs clear, unsuppress and its
audit event, suppression rules (CRUD, invalid pattern, test), settings,
device parents and parent suggestions."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.alarms.contract import AlarmEvent, Severity, raise_alarm
from app.api.deps import get_current_user
from app.api.routes import alerts as routes
from app.api.routes import devices as device_routes
from app.api.routes import topology as topology_routes
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.active_alert import ActiveAlert
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.topology_link import TopologyLink
from app.models.user import User

NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    async def nothing(*a, **k):
        return None

    async def no_redis():
        return None
    monkeypatch.setattr(routes, "notify_config_changed", nothing)
    monkeypatch.setattr(routes, "_redis", no_redis)


@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="al-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="al-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            core = Device(ip_address="10.3.0.1", hostname="core", status="up")
            dist = Device(ip_address="10.3.0.2", hostname="dist", status="up")
            acc = Device(ip_address="10.3.0.3", hostname="access", status="up")
            db.add_all([admin, op, core, dist, acc])
            await db.commit()
            for o in (admin, op, core, dist, acc):
                await db.refresh(o)
            db.add_all([TopologyLink(source_device_id=core.id, target_device_id=dist.id),
                        TopologyLink(source_device_id=acc.id, target_device_id=dist.id)])
            await db.commit()
            return {"admin": admin, "op": op, "core": core.id, "dist": dist.id, "acc": acc.id}
    return run(go())


def call(run, user, method, path, json=None, headers_out=False):
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(device_routes.router)
    app.include_router(topology_routes.router)
    app.dependency_overrides[get_current_user] = lambda: user

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.request(method, path, json=json)
            body = r.json() if r.content else None
            return (r.status_code, body, r.headers) if headers_out else (r.status_code, body)
    return run(go())


def alarm(run, dev, sev="major", msg="problem", source="threshold", ref="cpu_utilization", at=None):
    return run(raise_alarm(AlarmEvent(source=source, device_id=dev, severity=Severity.parse(sev),
                                      message=msg, at=at or NOW, rule_ref=ref))).alert_id


def test_lists_filter_and_count(run, estate):
    op = estate["op"]
    alarm(run, estate["core"], "critical", "CPU high", ref="a")
    alarm(run, estate["dist"], "minor", "Disk 85%", ref="b")
    alarm(run, estate["dist"], "major", "Syslog ERR: x", source="syslog", ref="syslog")
    code, rows = call(run, op, "GET", "/alerts/active")
    assert code == 200 and [r["severity"] for r in rows] == ["critical", "major", "minor"]
    assert rows[0]["device_label"] == "core"
    _, rows = call(run, op, "GET", "/alerts/active?severity=minor,major&source=syslog")
    assert [r["message"] for r in rows] == ["Syslog ERR: x"]
    _, rows = call(run, op, "GET", "/alerts/active?q=disk")
    assert len(rows) == 1
    _, counts = call(run, op, "GET", "/alerts/counts")
    assert counts["active"] == 3 and counts["by_severity"]["critical"] == 1
    code, rows, headers = call(run, op, "GET", "/alerts/all?limit=2", headers_out=True)
    assert len(rows) == 2 and headers["x-total-count"] == "3"


def test_acknowledge_keeps_the_alarm_open_and_clear_closes_it(run, estate):
    op = estate["op"]
    aid = alarm(run, estate["core"])
    code, row = call(run, op, "POST", f"/alerts/acknowledge/{aid}")
    assert code == 200 and row["resolved_at"] is None
    assert row["acknowledged_by_name"] == "al-op" and row["acknowledged_at"]
    _, counts = call(run, op, "GET", "/alerts/counts")
    assert counts["active"] == 1 and counts["acknowledged"] == 1
    code, row = call(run, op, "POST", f"/alerts/{aid}/clear")
    assert code == 200 and row["state"] == "cleared" and row["cleared_reason"] == "manual"
    assert call(run, op, "POST", f"/alerts/{aid}/clear")[0] == 409


def test_unsuppress_is_audited_and_correlation_shows_children(run, estate):
    op = estate["op"]

    async def parents():
        async with AsyncSessionLocal() as db:
            (await db.get(Device, estate["acc"])).parent_device_id = estate["dist"]
            await db.commit()
    run(parents())
    parent = alarm(run, estate["dist"], "critical", "Device unreachable: dist",
                   source="availability", ref="unreachable")
    child = alarm(run, estate["acc"], "major", "Device unreachable: access",
                  source="availability", ref="unreachable")
    _, rows = call(run, op, "GET", "/alerts/active")
    assert [r["id"] for r in rows] == [parent] and rows[0]["children_count"] == 1
    _, detail = call(run, op, "GET", f"/alerts/{parent}")
    assert [c["id"] for c in detail["children"]] == [child]
    _, sup = call(run, op, "GET", "/alerts/active?state=suppressed")
    assert sup[0]["suppressed_reason"] == "Parent down: dist"
    code, row = call(run, op, "POST", f"/alerts/{child}/unsuppress")
    assert code == 200 and row["state"] == "active"

    async def audit_rows():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(AuditEvent).where(
                AuditEvent.action == "alarm.unsuppress"))).scalars().all()
    [ev] = run(audit_rows())
    assert ev.object_id == str(child) and ev.detail["was"] == f"parent:{parent}"
    assert call(run, op, "POST", f"/alerts/{child}/unsuppress")[0] == 409


def test_suppression_rules_crud_validation_and_test(run, estate):
    admin, op = estate["admin"], estate["op"]
    alarm(run, estate["core"], "warning", "Fan 1 slow", ref="f1")
    alarm(run, estate["core"], "critical", "Fan 2 failed", ref="f2")
    body = {"name": "Fans", "severities": ["warning"], "message_regex": "(?i)fan"}
    assert call(run, op, "POST", "/alerts/suppression-rules", body)[0] == 403
    assert call(run, admin, "POST", "/alerts/suppression-rules",
                {**body, "message_regex": "(bad"})[0] == 422
    assert call(run, admin, "POST", "/alerts/suppression-rules",
                {**body, "scope_type": "group"})[0] == 422
    code, result = call(run, admin, "POST", "/alerts/suppression-rules/test", body)
    assert code == 200 and result["matched"] == 1 and result["total"] == 2
    code, created = call(run, admin, "POST", "/alerts/suppression-rules", body)
    assert code == 201 and created["scope_label"] == "All devices" and created["in_force"]
    code, updated = call(run, admin, "PUT", f"/alerts/suppression-rules/{created['id']}",
                         {**body, "enabled": False})
    assert code == 200 and not updated["in_force"]
    assert call(run, admin, "DELETE", f"/alerts/suppression-rules/{created['id']}")[0] == 204

    async def audit_types():
        async with AsyncSessionLocal() as db:
            return {e.object_type for e in (await db.execute(select(AuditEvent))).scalars().all()}
    assert "suppression_rule" in run(audit_types())


def test_settings_round_trip(run, estate):
    admin = estate["admin"]
    code, s = call(run, admin, "GET", "/alerts/settings")
    assert code == 200 and s["flood_device_limit"] == 20 and s["correlation_grace_s"] == 120
    body = {**{k: s[k] for k in ("hold_raise_seconds_default", "hold_clear_seconds_default",
                                 "flood_device_limit", "flood_device_window_s",
                                 "flood_global_limit", "flood_global_window_s", "flood_quiet_s",
                                 "correlation_enabled", "correlation_grace_s")},
            "hold_overrides": {"threshold": {"raise": 60, "clear": 120},
                               "syslog": {"raise": 30, "clear": 0}}}
    code, s = call(run, admin, "PUT", "/alerts/settings", body)
    assert code == 200
    # Syslog cannot hold (one-shot): the override is not stored.
    assert s["hold_overrides"] == {"threshold": {"raise": 60, "clear": 120}}
    assert call(run, estate["op"], "PUT", "/alerts/settings", body)[0] == 403
    assert call(run, admin, "PUT", "/alerts/settings", {**body, "flood_device_limit": 0})[0] == 422


def test_parents_set_bulk_cycle_and_suggest(run, estate):
    op = estate["op"]
    code, dev = call(run, op, "PUT", f"/devices/{estate['acc']}", {"parent_device_id": estate["dist"]})
    assert code == 200 and dev["parent_device_id"] == estate["dist"]
    assert call(run, op, "PUT", f"/devices/{estate['dist']}",
                {"parent_device_id": estate["acc"]})[0] == 422
    code, body = call(run, op, "GET", f"/topology/suggest-parents?root_ids={estate['core']}")
    assert code == 200
    got = {s["device_id"]: s["parent_device_id"] for s in body["suggestions"]}
    assert got == {estate["dist"]: estate["core"], estate["acc"]: estate["dist"]}
    code, done = call(run, op, "POST", "/devices/bulk-parent", {"assignments": [
        {"device_id": s["device_id"], "parent_device_id": s["parent_device_id"]}
        for s in body["suggestions"]]})
    assert code == 200 and len(done) == 2
    code, done = call(run, op, "POST", "/devices/bulk-parent",
                      {"device_ids": [estate["dist"], estate["acc"]], "parent_device_id": None})
    assert code == 200 and all(d["parent_device_id"] is None for d in done)

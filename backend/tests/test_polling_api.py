"""Polling settings API: who may change what, validation, effective view, poll now."""
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.api.deps import get_current_user
from app.api.routes import polling as polling_routes
from app.api.routes import subnet_groups as groups
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.user import User
from app.schemas.subnet_group import EntryIn, GrantAccess, GroupCreate

OFFICE = {
    "name": "Branch office hours",
    "default_interval_seconds": 900,
    "windows": [
        {"name": "Business hours", "days": 31, "start_local": "09:00",
         "end_local": "18:00", "interval_seconds": 60},
    ],
}


@pytest.fixture
def notices(monkeypatch):
    sent = []

    async def fake(message=None):
        sent.append(message or {"type": "config"})
    monkeypatch.setattr(polling_routes, "_notify_poller", fake)
    return sent


@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="poll-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            operator = User(username="poll-op", role="operator", is_active=True,
                            hashed_password=hash_password("Oper-pass-1"))
            mine = Device(ip_address="10.1.0.1", hostname="core-sw", status="up")
            other = Device(ip_address="10.2.0.1", hostname="edge", status="up")
            db.add_all([admin, operator, mine, other])
            await db.commit()
            for obj in (admin, operator, mine, other):
                await db.refresh(obj)
            group = await groups.create_group(
                GroupCreate(name="Branch A", entries=[EntryIn(value="10.1.0.0/24")],
                            default_password="Temp-pass-1"),
                db=db, user=admin,
            )
            await groups.grant_access(
                group.id, GrantAccess(username="limited-op", role="operator",
                                      access_level="operate"), db=db, _=admin)
            limited = (await db.execute(
                select(User).where(User.username == "limited-op"))).scalar_one()
            return {"admin": admin, "operator": operator, "limited": limited,
                    "mine": mine.id, "other": other.id, "group": group.id}
    return run(go())


def call(run, user, method, path, json=None):
    app = FastAPI()
    app.include_router(polling_routes.router)
    app.dependency_overrides[get_current_user] = lambda: user

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.request(method, path, json=json)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


# ── Profiles ──────────────────────────────────────────────────────────────

def test_profile_defaults_to_ist_and_reports_its_current_state(run, estate, notices):
    code, body = call(run, estate["admin"], "POST", "/polling/profiles", OFFICE)
    assert code == 201
    assert body["timezone"] == "Asia/Kolkata"
    assert body["windows"][0]["start_local"] == "09:00:00"
    assert body["now_interval"] in (60, 900)


def test_operator_cannot_edit_the_profile_library(run, estate, notices):
    assert call(run, estate["operator"], "POST", "/polling/profiles", OFFICE)[0] == 403


@pytest.mark.parametrize("change", [
    {"timezone": "Mars/Olympus"},
    {"default_interval_seconds": 5},
    {"windows": [{"name": "x", "days": 0, "start_local": "09:00", "end_local": "10:00",
                  "interval_seconds": 60}]},
])
def test_profile_validation(run, estate, notices, change):
    assert call(run, estate["admin"], "POST", "/polling/profiles", {**OFFICE, **change})[0] == 422


def test_profile_in_use_cannot_be_deleted(run, estate, notices):
    _, profile = call(run, estate["admin"], "POST", "/polling/profiles", OFFICE)
    call(run, estate["admin"], "POST", "/polling/policies", {
        "scope_type": "group", "scope_id": estate["group"], "component": "interfaces",
        "profile_id": profile["id"]})
    code, body = call(run, estate["admin"], "DELETE", f"/polling/profiles/{profile['id']}")
    assert code == 409
    assert body["detail"]["used_by"] == ["Group: Branch A (interfaces)"]


# ── Policies: permissions and validation ─────────────────────────────────

def test_estate_and_group_settings_are_admin_only(run, estate, notices):
    for body in ({"scope_type": "global", "component": "interfaces", "interval_seconds": 300},
                 {"scope_type": "group", "scope_id": estate["group"], "component": "all",
                  "interval_seconds": 300}):
        assert call(run, estate["operator"], "POST", "/polling/policies", body)[0] == 403
        assert call(run, estate["admin"], "POST", "/polling/policies", body)[0] == 201


def test_operator_overrides_an_interface_and_saving_again_replaces_it(run, estate, notices):
    body = {"scope_type": "device", "scope_id": estate["mine"], "component": "interfaces",
            "target": "Gi0/0", "interval_seconds": 30}
    code, first = call(run, estate["operator"], "POST", "/polling/policies", body)
    assert code == 201
    code, second = call(run, estate["operator"], "POST", "/polling/policies",
                        {**body, "interval_seconds": 60})
    assert code == 200 and second["id"] == first["id"] and second["interval_seconds"] == 60
    assert notices == [{"type": "config"}, {"type": "config"}]


def test_restricted_operator_cannot_reach_devices_outside_its_groups(run, estate, notices):
    body = {"scope_type": "device", "component": "system", "interval_seconds": 60}
    assert call(run, estate["limited"], "POST", "/polling/policies",
                {**body, "scope_id": estate["mine"]})[0] == 201
    assert call(run, estate["limited"], "POST", "/polling/policies",
                {**body, "scope_id": estate["other"]})[0] == 404


@pytest.mark.parametrize("body", [
    # Below the interface floor.
    {"component": "interfaces", "interval_seconds": 10},
    # Availability cannot be switched off.
    {"component": "availability", "enabled": False},
    # Both an interval and a profile.
    {"component": "system", "interval_seconds": 60, "profile_id": 1},
    # Only interfaces and storage take a target.
    {"component": "system", "target": "eth0", "interval_seconds": 60},
])
def test_policy_validation(run, estate, notices, body):
    full = {"scope_type": "device", "scope_id": estate["mine"], **body}
    assert call(run, estate["admin"], "POST", "/polling/policies", full)[0] == 422


def test_policy_changes_are_audited(run, estate, notices):
    call(run, estate["admin"], "POST", "/polling/policies", {
        "scope_type": "device", "scope_id": estate["mine"], "component": "interfaces",
        "target": "Gi0/0", "enabled": False})

    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(AuditEvent).where(
                AuditEvent.object_type == "polling_policy"))).scalars().all()
    rows = run(go())
    assert [r.action for r in rows] == ["polling_policy.create"]
    assert rows[0].detail["values"]["target"] == "Gi0/0"
    assert rows[0].detail["values"]["enabled"] is False


# ── Bulk ──────────────────────────────────────────────────────────────────

def test_bulk_sets_then_resets_many_interfaces(run, estate, notices):
    body = {"device_ids": [estate["mine"]], "targets": ["Gi0/1", "Gi0/2"],
            "component": "interfaces", "interval_seconds": 120}
    assert call(run, estate["operator"], "POST", "/polling/policies/bulk", body)[1] == {"changed": 2}
    _, rows = call(run, estate["admin"], "GET", "/polling/policies?scope_type=device")
    assert sorted(r["target"] for r in rows) == ["Gi0/1", "Gi0/2"]
    call(run, estate["operator"], "POST", "/polling/policies/bulk", {**body, "reset": True})
    assert call(run, estate["admin"], "GET", "/polling/policies?scope_type=device")[1] == []


# ── Effective view ────────────────────────────────────────────────────────

def test_effective_view_names_where_each_setting_comes_from(run, estate, notices):
    admin = estate["admin"]
    call(run, admin, "POST", "/polling/policies", {
        "scope_type": "group", "scope_id": estate["group"], "component": "interfaces",
        "interval_seconds": 300})
    call(run, admin, "POST", "/polling/policies", {
        "scope_type": "device", "scope_id": estate["mine"], "component": "interfaces",
        "target": "Gi0/0", "interval_seconds": 30})
    code, body = call(run, admin, "GET", f"/polling/effective?device_id={estate['mine']}")
    assert code == 200
    comps = {c["component"]: c for c in body["components"]}
    assert comps["interfaces"]["interval"] == 300
    assert comps["interfaces"]["source"]["label"] == "Group: Branch A"
    assert comps["system"]["source"]["label"] == "Built-in default"
    uplink = body["targets"]["interfaces"][0]
    assert (uplink["target"], uplink["interval"], uplink["source"]["label"]) == (
        "Gi0/0", 30, "This interface")


# ── Poll now ──────────────────────────────────────────────────────────────

def test_poll_now_is_queued_and_audited(run, estate, notices):
    code, _ = call(run, estate["operator"], "POST", f"/polling/devices/{estate['mine']}/poll-now")
    assert code == 202
    assert notices == [{"type": "poll_now", "device_id": estate["mine"]}]

    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(AuditEvent.action).where(
                AuditEvent.action == "polling.poll_now"))).scalars().all()
    assert run(go()) == ["polling.poll_now"]


def test_auditor_cannot_poll_now(run, estate, notices):
    auditor = User(id=999, username="aud", role="auditor", is_active=True,
                   hashed_password="x", device_scope="all")
    assert call(run, auditor, "POST", f"/polling/devices/{estate['mine']}/poll-now")[0] == 403

"""An auditor has no Dashboard, MIB Browser, Alerts or Logs page, and the server
refuses the data behind them too. Hiding a page does not withhold its data.

Every route on these routers is checked, so one added later cannot slip through.
The routes are driven over ASGI because the refusal lives in the dependency,
which calling a handler directly would skip.
"""
import json

import httpx
import pytest
from fastapi import FastAPI

from app.api.deps import get_current_user
from app.api.routes import agent_scripts, alerts, dashboard, snmp, syslogs
from app.api.routes import ws as ws_routes
from app.models.user import User

ROUTERS = [agent_scripts.router, alerts.router, dashboard.router, snmp.router, syslogs.router]
ROUTES = [
    (method, route.path.replace("{alert_id}", "1").replace("{rule_id}", "1").replace("{key}", "x"))
    for router in ROUTERS
    for route in router.routes
    for method in route.methods
]


def _status(run, role, method, path, device_scope="all"):
    app = FastAPI()
    for router in ROUTERS:
        app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: User(
        id=1, username="someone", role=role, is_active=True,
        hashed_password="x", device_scope=device_scope,
    )

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return (await client.request(method, path)).status_code
    return run(go())


def test_the_routes_were_found():
    paths = {path for _, path in ROUTES}
    assert {"/dashboard/pulse", "/dashboard/summary", "/alerts/active", "/alerts/all",
            "/alerts/rules", "/syslogs", "/snmp/get"} <= paths


@pytest.mark.parametrize("device_scope", ["all", "groups"])
@pytest.mark.parametrize("method,path", ROUTES)
def test_auditor_is_refused(run, method, path, device_scope):
    assert _status(run, "auditor", method, path, device_scope) == 403


@pytest.mark.parametrize("role", ["admin", "operator"])
@pytest.mark.parametrize(
    "path", ["/dashboard/pulse", "/alerts/active", "/alerts/all", "/alerts/rules", "/syslogs"],
)
def test_other_roles_still_read(run, role, path):
    assert _status(run, role, "GET", path) == 200


def test_live_feed_gives_an_auditor_status_updates_only():
    status = json.dumps({"type": "poll_result", "device_id": 5})
    alert = json.dumps({"type": "alert", "device_id": 5, "message": "down"})
    syslog = json.dumps({"type": "syslog", "device_id": 5, "message": "login failed"})

    for scope in (None, {5}):
        assert ws_routes._visible(status, scope, True) is True
        assert ws_routes._visible(alert, scope, True) is False
        assert ws_routes._visible(syslog, scope, True) is False
        assert ws_routes._visible("not json", scope, True) is False
    assert ws_routes._visible(status, {6}, True) is False


def test_live_feed_is_unchanged_for_other_roles():
    alert = json.dumps({"type": "alert", "device_id": 5})
    assert ws_routes._visible(alert, None) is True
    assert ws_routes._visible(alert, {5}) is True
    assert ws_routes._visible(alert, {6}) is False

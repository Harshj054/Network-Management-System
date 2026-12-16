"""Task 9.1: dashboard builder, widget data, multi-threshold styling,
KPIs with Green/Amber/Red zones and PDF/XLSX export (RFP #24, email excluded).
"""
import io
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app import audit
from app.api.deps import get_current_user
from app.api.routes import dashboards as routes
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.dashboards import kpi as K
from app.dashboards import widgets as W
from app.models.active_alert import ActiveAlert
from app.models.audit_event import AuditEvent
from app.models.availability import DeviceStateChange, PollerRun
from app.models.dashboards import KpiDefinition
from app.models.device import Device
from app.models.metric import Metric
from app.models.telemetry import QosProbe
from app.models.user import User

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture
def people(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="d-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="d-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            op2 = User(username="d-op2", role="operator", is_active=True,
                       hashed_password=hash_password("Oper-pass-2"))
            aud = User(username="d-aud", role="auditor", is_active=True,
                       hashed_password=hash_password("Audit-pass-1"))
            lim = User(username="d-lim", role="operator", is_active=True, device_scope="groups",
                       hashed_password=hash_password("Lim-pass-123"))
            core = Device(ip_address="10.90.0.1", hostname="core", status="up", vendor="Cisco",
                          device_type="router", location="Bangalore")
            edge = Device(ip_address="10.90.0.2", hostname="edge", status="down", vendor="Juniper",
                          device_type="switch", location="Mumbai")
            srv = Device(ip_address="10.90.0.3", hostname="srv", status="up", vendor="Linux",
                         device_type="server", location="bangalore ")
            db.add_all([admin, op, op2, aud, lim, core, edge, srv])
            await db.flush()
            rows = []
            for i in range(12):
                t = NOW - timedelta(minutes=5 * i + 1)
                rows += [Metric(timestamp=t, device_id=core.id, metric_name="cpu_utilization",
                                metric_value=80 + (i % 3), labels={}, label_hash=""),
                         Metric(timestamp=t, device_id=edge.id, metric_name="cpu_utilization",
                                metric_value=20, labels={}, label_hash=""),
                         Metric(timestamp=t, device_id=srv.id, metric_name="cpu_utilization",
                                metric_value=50, labels={}, label_hash="")]
            db.add_all(rows)
            db.add_all([
                ActiveAlert(device_id=edge.id, message="Device unreachable", severity="critical",
                            state="active", triggered_at=NOW - timedelta(minutes=30)),
                ActiveAlert(device_id=core.id, message="CPU high", severity="minor",
                            state="active", triggered_at=NOW - timedelta(minutes=20)),
                ActiveAlert(device_id=core.id, message="Hidden by rule", severity="major",
                            state="suppressed", triggered_at=NOW - timedelta(minutes=10)),
                ActiveAlert(device_id=srv.id, message="Old", severity="warning", state="cleared",
                            triggered_at=NOW - timedelta(hours=2), resolved_at=NOW - timedelta(hours=1)),
            ])
            start = NOW - timedelta(days=2)
            db.add(PollerRun(started_at=start, last_seen_at=NOW))
            db.add_all([
                DeviceStateChange(device_id=core.id, state="up", changed_at=start),
                DeviceStateChange(device_id=srv.id, state="up", changed_at=start),
                DeviceStateChange(device_id=edge.id, state="up", changed_at=start),
                DeviceStateChange(device_id=edge.id, state="down", previous_state="up",
                                  changed_at=NOW - timedelta(hours=12)),
            ])
            db.add(QosProbe(device_id=core.id, source="ipsla", probe_key="1", name="wan1",
                            op_type="udp-jitter", target="10.1.1.1", last_ok=False,
                            last_values={"rtt_ms": 40, "jitter_ms": 9, "loss_pct": 2}))
            await db.commit()
            for o in (admin, op, op2, aud, lim):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, op2=op2, aud=aud, lim=lim,
                                   core=core.id, edge=edge.id, srv=srv.id)
    return run(go())


def call(run, user, method, path, body=None, params=None, raw=False):
    app = FastAPI()
    app.include_router(routes.router)

    async def as_user():
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = as_user

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as c:
            r = await c.request(method, path, json=body, params=params)
            if raw:
                return r
            ct = r.headers.get("content-type", "")
            return r.status_code, (r.json() if r.content and "json" in ct else r.content)
    return run(go())


def actions(run, prefix):
    async def go():
        async with AsyncSessionLocal() as db:
            return [e.action for e in (await db.execute(select(AuditEvent).where(
                AuditEvent.action.like(f"{prefix}%")).order_by(AuditEvent.seq))).scalars()]
    return run(go())


# ── pure maths ────────────────────────────────────────────────────────────

def test_zones_periods_and_period_bound_targets():
    assert [K.zone(v, 99.9, 99.5, 99) for v in (99.95, 99.6, 99.2, None)] == \
        ["green", "amber", "red", "unknown"]
    assert [K.zone(v, 10, 20, 30, "lower") for v in (5, 15, 25)] == ["green", "amber", "red"]
    with pytest.raises(ValueError):
        K.validate_thresholds(90, 95, 80, "higher")
    with pytest.raises(ValueError):
        K.validate_thresholds(10, 5, 30, "lower")
    at = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
    s, _ = K.current_window("week", at)
    assert s.isoformat() == "2026-11-30T00:00:00+05:30"
    ps, pe = K.previous_window("quarter", at)
    assert (ps.isoformat()[:10], pe.isoformat()[:10]) == ("2026-07-01", "2026-10-01")
    kpi = {"target": 99.9, "amber": 99.5, "red": 99,
           "targets": [{"start": "2026-01-01", "end": None, "target": 99, "amber": 98, "red": 97},
                       {"start": "2026-12-01", "end": "2026-12-31", "target": 95, "amber": 90,
                        "red": 80}]}
    assert K.target_for(kpi, at)["target"] == 95
    assert K.target_for(kpi, datetime(2026, 6, 1, tzinfo=timezone.utc))["target"] == 99
    assert K.target_for(kpi, datetime(2025, 6, 1, tzinfo=timezone.utc))["override"] is None
    th = [{"op": "gte", "value": 75, "level": "amber"}, {"op": "gte", "value": 90, "level": "red"},
          {"op": "lt", "value": 75, "level": "green"}]
    assert [W.level_for(v, th) for v in (95, 80, 10, None)] == ["red", "amber", "green", None]


# ── dashboards ────────────────────────────────────────────────────────────

def test_crud_visibility_layout_and_audit(run, people):
    st, d = call(run, people.op, "POST", "/dashboards",
                 {"name": "NOC", "filters": {"fixed": {"vendor": "Cisco"}, "dynamic": ["period"]}})
    assert st == 201 and d["can_edit"] and d["widgets"] == []
    assert call(run, people.aud, "POST", "/dashboards", {"name": "x"})[0] == 403
    assert call(run, people.op, "POST", "/dashboards",
                {"name": "bad", "filters": {"fixed": {"colour": "red"}}})[0] == 422
    did = d["id"]
    # Personal: invisible to another operator, visible to admins.
    assert call(run, people.op2, "GET", f"/dashboards/{did}")[0] == 404
    assert call(run, people.admin, "GET", f"/dashboards/{did}")[0] == 200
    st, lst = call(run, people.op2, "GET", "/dashboards")
    assert [p["key"] for p in lst["predefined"]] == ["availability", "performance", "capacity"]
    assert lst["dashboards"] == []
    assert call(run, people.op, "PUT", f"/dashboards/{did}", {"shared": True})[0] == 200
    st, seen = call(run, people.op2, "GET", f"/dashboards/{did}")
    assert st == 200 and seen["can_edit"] is False
    assert call(run, people.op2, "PUT", f"/dashboards/{did}", {"name": "mine"})[0] == 403

    st, w1 = call(run, people.op, "POST", f"/dashboards/{did}/widgets",
                  {"title": "CPU", "type": "gauge", "x": 0, "y": 0, "w": 4, "h": 3,
                   "config": {"source": "metric", "metric": "cpu_utilization",
                              "thresholds": [{"op": "gte", "value": 75, "level": "red"}]}})
    assert st == 201
    assert call(run, people.op, "POST", f"/dashboards/{did}/widgets",
                {"title": "x", "type": "sparkle"})[0] == 422
    assert call(run, people.op, "POST", f"/dashboards/{did}/widgets",
                {"title": "x", "type": "tile", "x": 10, "w": 4})[0] == 422
    assert call(run, people.op, "POST", f"/dashboards/{did}/widgets",
                {"title": "x", "type": "tile", "config": {"thresholds": [
                    {"op": "gt", "value": i} for i in range(11)]}})[0] == 422
    st, w2 = call(run, people.op, "POST", f"/dashboards/{did}/widgets",
                  {"title": "Alarms", "type": "alarms", "x": 4, "y": 0, "w": 8, "h": 4})
    st, lay = call(run, people.op, "PUT", f"/dashboards/{did}/layout", {"widgets": [
        {"id": w1["id"], "x": 11, "y": -2, "w": 6, "h": 40}, {"id": w2["id"], "x": 0, "y": 5,
                                                            "w": 4, "h": 4}]})
    assert lay["moved"] == 2
    pos = {w["id"]: (w["x"], w["y"], w["w"], w["h"]) for w in lay["widgets"]}
    assert pos[w1["id"]] == (6, 0, 6, 24) and pos[w2["id"]] == (0, 5, 4, 4)
    st, w1b = call(run, people.op, "PUT", f"/dashboards/{did}/widgets/{w1['id']}",
                   {"title": "CPU %", "type": "tile", "x": 0, "y": 0, "w": 3, "h": 2,
                    "config": {"source": "metric", "metric": "cpu_utilization"}})
    assert st == 200 and w1b["type"] == "tile"
    st, cl = call(run, people.op2, "POST", f"/dashboards/{did}/clone")
    assert st == 201 and cl["mine"] and len(cl["widgets"]) == 2 and cl["shared"] is False
    assert call(run, people.op, "DELETE", f"/dashboards/{did}/widgets/{w2['id']}")[0] == 204
    assert call(run, people.op2, "DELETE", f"/dashboards/{did}")[0] == 403
    assert call(run, people.op, "DELETE", f"/dashboards/{did}")[0] == 204
    assert actions(run, "dashboard.") == ["dashboard.create", "dashboard.update",
                                          "dashboard.layout", "dashboard.create",
                                          "dashboard.delete"]
    acts = actions(run, "dashboard_widget.")
    assert acts.count("dashboard_widget.create") == 4 and "dashboard_widget.update" in acts
    assert "dashboard_widget.delete" in acts


def test_dynamic_filters_only_where_allowed(run, people):
    st, d = call(run, people.op, "POST", "/dashboards", {
        "name": "Cisco", "filters": {"fixed": {"vendor": "Cisco"}, "dynamic": ["period", "location"]}})
    did = d["id"]
    call(run, people.op, "POST", f"/dashboards/{did}/widgets",
         {"title": "n", "type": "tile", "config": {"source": "devices", "measure": "total"}})
    st, data = call(run, people.op, "GET", f"/dashboards/{did}/data")
    assert data["widgets"][0]["data"]["value"] == 1          # core only
    assert call(run, people.op, "GET", f"/dashboards/{did}/data", params={"vendor": "Linux"})[0] == 422
    st, data = call(run, people.op, "GET", f"/dashboards/{did}/data", params={"location": "Mumbai"})
    assert data["filters"] == {"vendor": "Cisco", "location": "Mumbai"}
    assert data["widgets"][0]["data"]["value"] == 0


def test_widget_types_return_sane_data(run, people):
    def w(type_, **config):
        st, body = call(run, people.op, "POST", "/dashboards/widget-data",
                        {"type": type_, "config": config})
        assert st == 200, body
        return body

    g = w("gauge", source="metric", metric="cpu_utilization", aggregation="max",
          thresholds=[{"op": "gte", "value": 75, "level": "red"}])
    assert g["kind"] == "value" and g["value"] == 82 and g["level"] == "red" and g["unit"] == "%"
    top = w("topn", source="metric", metric="cpu_utilization", group_by="device", limit=2,
            thresholds=[{"op": "gte", "value": 75, "level": "red"},
                        {"op": "lt", "value": 75, "level": "green"}])
    assert [r["label"] for r in top["rows"]] == ["core", "srv"]
    assert [r["level"] for r in top["rows"]] == ["red", "green"]
    asc = w("topn", source="metric", metric="cpu_utilization", group_by="device", order="asc")
    assert asc["rows"][0]["label"] == "edge"
    bar = w("bar", source="metric", metric="cpu_utilization", group_by="location")
    assert {r["label"] for r in bar["rows"]} == {"Bangalore", "Mumbai", "bangalore"} or \
        len(bar["rows"]) >= 2
    line = w("line", source="metric", metric="cpu_utilization", group_by="device", limit=2,
             period="1h")
    assert line["kind"] == "series" and len(line["series"]) == 2 and line["series"][0]["points"]
    agg = w("area", source="metric", metric="cpu_utilization", group_by="none", period="1h")
    assert len(agg["series"]) == 1
    srch = w("table", source="metric", metric="cpu_utilization", group_by="device", search="ed")
    assert [r["label"] for r in srch["rows"]] == ["edge"]

    pie = w("pie", source="devices", group_by="status")
    assert {r["label"]: r["value"] for r in pie["rows"]} == {"up": 2, "down": 1}
    up = w("gauge", source="devices", measure="up_pct")
    assert round(up["value"], 1) == 66.7
    alarms = w("alarms")
    assert [r["severity"] for r in alarms["rows"]] == ["critical", "minor"]   # suppressed/cleared out
    sev = w("pie", source="alarms")
    assert {r["label"]: r["value"] for r in sev["rows"]} == {"Critical": 1, "Minor": 1}
    assert w("tile", source="alarms")["value"] == 2
    avail = w("topn", source="availability", period="24h", group_by="device", order="asc")
    assert avail["rows"][0]["label"] == "edge" and avail["rows"][0]["value"] < 100
    assert w("gauge", source="availability", period="24h")["value"] < 100
    q = w("table", source="qos", metric="jitter_ms")
    assert q["rows"][0]["value"] == 9
    assert w("tile", source="qos", measure="failing")["value"] == 1
    lc = w("pie", source="lifecycle")
    assert {r["key"]: r["value"] for r in lc["rows"]} == {"no_record": 3}
    m = w("map")
    assert m["kind"] == "map" and m["devices"] == []
    assert call(run, people.op, "POST", "/dashboards/widget-data",
                {"type": "tile", "config": {"source": "metric"}})[0] == 422
    assert call(run, people.op, "POST", "/dashboards/widget-data",
                {"type": "tile", "config": {"source": "nope"}})[0] == 422


def test_device_scope_restricts_every_widget(run, people):
    st, body = call(run, people.lim, "POST", "/dashboards/widget-data",
                    {"type": "tile", "config": {"source": "devices", "measure": "total"}})
    assert body["value"] == 0
    st, body = call(run, people.lim, "POST", "/dashboards/widget-data", {"type": "alarms"})
    assert body["rows"] == []
    st, body = call(run, people.lim, "POST", "/dashboards/widget-data",
                    {"type": "topn", "config": {"source": "metric", "metric": "cpu_utilization"}})
    assert body["rows"] == []


def test_kpis_crud_evaluate_and_scorecard(run, people):
    assert call(run, people.op, "POST", "/kpis", {
        "name": "bad", "source": "availability", "target": 90, "amber": 95, "red": 80})[0] == 422
    assert call(run, people.op, "POST", "/kpis", {
        "name": "nometric", "source": "metric", "target": 1, "amber": 1, "red": 1})[0] == 422
    st, cpu = call(run, people.op, "POST", "/kpis", {
        "name": "Core CPU", "source": "metric", "metric_name": "cpu_utilization",
        "aggregation": "max", "period": "day", "direction": "lower", "unit": "%",
        "target": 70, "amber": 85, "red": 95, "scope": {"vendor": "Cisco"}})
    assert st == 201
    st, av = call(run, people.op, "POST", "/kpis", {
        "name": "Availability", "source": "availability", "period": "day", "unit": "%",
        "target": 99.9, "amber": 99.5, "red": 99,
        "targets": [{"start": "2000-01-01", "target": 10, "amber": 5, "red": 1}]})
    st, al = call(run, people.op, "POST", "/kpis", {
        "name": "Critical alarms", "source": "alarms", "period": "day", "direction": "lower",
        "target": 0, "amber": 2, "red": 5, "scope": {"severity": ["critical"]}})
    assert call(run, people.op, "POST", "/kpis", {
        "name": "Core CPU", "source": "alarms", "target": 1, "amber": 1, "red": 1,
        "direction": "lower"})[0] == 409
    st, e = call(run, people.op, "GET", f"/kpis/{cpu['id']}/evaluate")
    assert e["value"] == 82 and e["zone"] == "amber" and e["samples"] > 0
    st, e = call(run, people.op, "GET", f"/kpis/{av['id']}/evaluate")
    assert e["target"] == 10 and e["override"]["start"] == "2000-01-01" and e["zone"] == "green"
    st, e = call(run, people.op, "GET", f"/kpis/{al['id']}/evaluate")
    # The critical alarm was raised 30 minutes ago; early after IST midnight
    # it may fall in the previous day.
    assert e["value"] + (e["previous"]["value"] or 0) >= 1
    st, sc = call(run, people.aud, "GET", "/kpis/scorecard")
    assert len(sc["kpis"]) == 3 and sum(sc["zones"].values()) == 3
    st, kw = call(run, people.op, "POST", "/dashboards/widget-data",
                  {"type": "kpi", "config": {"kpi_id": cpu["id"]}})
    assert kw["zone"] == "amber" and kw["target"] == 70
    st, upd = call(run, people.op, "PUT", f"/kpis/{cpu['id']}", {
        "name": "Core CPU", "source": "metric", "metric_name": "cpu_utilization",
        "aggregation": "max", "direction": "lower", "target": 90, "amber": 95, "red": 99})
    assert st == 200 and upd["target"] == 90
    assert call(run, people.aud, "DELETE", f"/kpis/{al['id']}")[0] == 403
    assert call(run, people.op, "DELETE", f"/kpis/{al['id']}")[0] == 204
    assert actions(run, "kpi.") == ["kpi.create"] * 3 + ["kpi.update", "kpi.delete"]


def test_predefined_dashboards_data_clone_and_exports(run, people):
    for key in ("availability", "performance", "capacity"):
        st, d = call(run, people.aud, "GET", f"/dashboards/predefined/{key}/data",
                     params={"period": "24h"})
        assert st == 200 and d["widgets"]
        assert not [w for w in d["widgets"] if w["data"].get("kind") == "error"], key
    assert call(run, people.op, "GET", "/dashboards/predefined/nope/data")[0] == 404
    st, cl = call(run, people.op, "POST", "/dashboards/predefined/performance/clone")
    assert st == 201 and len(cl["widgets"]) >= 5 and cl["can_edit"]

    r = call(run, people.op, "GET", f"/dashboards/{cl['id']}/export", params={"format": "xlsx"},
             raw=True)
    assert r.status_code == 200 and "spreadsheetml" in r.headers["content-type"]
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames[0] == "Summary" and len(wb.sheetnames) > 1
    try:
        import weasyprint  # noqa: F401
    except Exception:
        pytest.skip("WeasyPrint not installed here")
    r = call(run, people.op, "GET", "/dashboards/predefined/availability/export",
             params={"format": "pdf"}, raw=True)
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    assert actions(run, "dashboard.export") == ["dashboard.export", "dashboard.export"]

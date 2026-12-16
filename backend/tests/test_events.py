"""Event ingestion and classification (Task 4.3, RFP #15, #11): JSONPath
mapping, severity and category, classification rules, the API-key REST
endpoint, the API poller, append-only history, and alarms through K1."""
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text

from app.alarms.contract import Severity
from app.api.deps import get_current_user
from app.api.routes import events as routes
from app.core import realtime
from app.core.database import AsyncSessionLocal
from app.core.security import decrypt_value, hash_password
from app.events import classify as CL
from app.events import jsonpath, poller
from app.models.active_alert import ActiveAlert
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.event import ClassificationRule, Event, EventSource
from app.models.user import User


# ── Pure parts ─────────────────────────────────────────────────────────────

def test_jsonpath_subset():
    doc = {"result": [{"id": 1, "host": {"name": "a"}}, {"id": 2, "host": {"name": "b"}}],
           "odd key": 5}
    assert jsonpath.find(doc, "$.result[*].host.name") == ["a", "b"]
    assert jsonpath.find(doc, "$.result[1].id") == [2]
    assert jsonpath.first(doc, "$['odd key']") == 5
    assert jsonpath.first(doc, ["$.missing", "$.result[0].id"]) == 1
    assert jsonpath.first(doc, "literal") == "literal"
    for bad in ("result", "$.a..b", "$.a[?(@.x)]"):
        with pytest.raises(jsonpath.PathError):
            jsonpath.parse(bad)


def test_normalise_maps_severity_status_and_time():
    n = CL.normalise({"title": "Disk full on /var", "level": "High", "hostname": "db-01",
                      "status": "PROBLEM", "clock": 1764900000, "eventid": "77"},
                     {"message": "$.title", "external_id": "$.eventid"})
    assert (n.message, n.severity, n.host, n.status, n.external_id) == (
        "Disk full on /var", Severity.MAJOR, "db-01", "problem", "77")
    assert n.occurred_at.year == 2025
    assert CL.fingerprint(n) == "77"
    ok = CL.normalise({"message": "Disk ok", "severity": "disaster", "status": "RESOLVED"}, {})
    assert ok.status == "resolved" and ok.severity is Severity.CRITICAL
    assert CL.parse_severity("3") is Severity.MINOR and CL.parse_severity(None) is Severity.WARNING


def test_classification_first_match_wins_and_categories_are_guessed():
    n = CL.normalise({"message": "Failed password for root from 1.2.3.4", "severity": "warning",
                      "host": "fw-1"}, {})
    assert CL.classify(n, [], None).category == "security"
    assert CL.classify(n, [], None).action == "alarm"
    rules = [SimpleNamespace(id=1, name="noise", source_id=None, match_severities=None,
                             message_regex="^Failed password", host_regex=None, match_fields={},
                             action="drop", set_severity=None, set_category=None),
             SimpleNamespace(id=2, name="all", source_id=None, match_severities=None,
                             message_regex=None, host_regex=None, match_fields={},
                             action="alarm", set_severity="critical", set_category="other")]
    defs = [CL.RuleDef.of(r) for r in rules]
    assert CL.classify(n, defs, None).action == "drop"
    v = CL.classify(CL.normalise({"message": "CPU 99% on app-3"}, {}), defs, None)
    assert (v.action, v.severity, v.category, v.rule_id) == ("alarm", Severity.CRITICAL,
                                                             "other", 2)
    assert CL.guess_category("Link down on Gi0/1") == "availability"
    assert CL.guess_category("Latency high") == "performance"
    assert CL.guess_category("Volume /data 95% full") == "capacity"
    info = CL.classify(CL.normalise({"message": "backup done", "severity": "info"}, {}), [], None)
    assert info.action == "store"


# ── API ────────────────────────────────────────────────────────────────────

@pytest.fixture
def pubs(monkeypatch):
    seen = []

    async def publish(redis, ev):
        seen.append(ev)
        return True
    monkeypatch.setattr(realtime, "publish", publish)
    return seen


@pytest.fixture
def estate(run, monkeypatch):
    async def none():
        return None
    monkeypatch.setattr(routes, "redis_client", none)

    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="e-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="e-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            d = Device(ip_address="10.9.9.9", hostname="db-01.example.net", status="up")
            db.add_all([admin, op, d])
            await db.commit()
            for o in (admin, op, d):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, dev=d.id)
    return run(go())


def call(run, user, method, path, json_body=None, headers=None):
    app = FastAPI()
    app.include_router(routes.router)
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.request(method, path, json=json_body, headers=headers)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


def rows(run, model, *where):
    async def go():
        async with AsyncSessionLocal() as db:
            key = model.seq if model is AuditEvent else model.id
            return (await db.execute(select(model).where(*where).order_by(key))
                    ).scalars().all()
    return run(go())


def test_push_source_key_ingest_classify_alarm_and_clear(run, estate, pubs):
    body = {"name": "Zabbix", "kind": "push", "default_category": None}
    assert call(run, estate.op, "POST", "/events/sources", body)[0] == 403
    code, src = call(run, estate.admin, "POST", "/events/sources", body)
    assert code == 201 and src["api_key"].startswith("nmsev_")
    key = src["api_key"]
    assert src["api_key_prefix"] == key[:12]
    code, listed = call(run, estate.op, "GET", "/events/sources")
    assert "api_key" not in listed[0]

    rule = {"name": "drop heartbeats", "message_regex": "heartbeat", "action": "drop",
            "priority": 10}
    assert call(run, estate.admin, "POST", "/events/rules", rule)[0] == 201
    assert call(run, estate.admin, "POST", "/events/rules",
                {**rule, "message_regex": "(unclosed"})[0] == 422

    assert call(run, None, "POST", "/events/ingest", {"message": "x"})[0] == 401
    assert call(run, None, "POST", "/events/ingest", {"message": "x"},
                {"X-API-Key": "nmsev_wrong"})[0] == 401
    batch = {"events": [
        {"message": "Service down", "severity": "high", "host": "db-01", "key": "svc-1"},
        {"message": "heartbeat", "severity": "info"},
        {"message": "nightly backup finished", "severity": "info", "host": "10.9.9.9"},
        {"message": "Service down", "severity": "high", "host": "db-01", "key": "svc-1"},
    ]}
    code, res = call(run, None, "POST", "/events/ingest", batch,
                     {"Authorization": f"Bearer {key}"})
    assert code == 200
    assert (res["received"], res["alarmed"], res["stored"], res["dropped"]) == (4, 2, 1, 1)
    [a] = rows(run, ActiveAlert)
    assert (a.source, a.severity, a.device_id, a.count, a.category) == (
        "event", "major", estate.dev, 2, "availability")
    assert a.message == "[Zabbix] Service down"
    evs = rows(run, Event)
    assert [e.action for e in evs] == ["alarm", "stored", "alarm"]
    assert evs[1].device_id == estate.dev and evs[1].category == "other"
    assert sum(isinstance(p, realtime.EventIngested) for p in pubs) == 3

    code, res = call(run, None, "POST", "/events/ingest",
                     {"message": "Service up", "status": "OK", "host": "db-01", "key": "svc-1"},
                     {"X-API-Key": key})
    assert res["cleared"] == 1
    [a] = rows(run, ActiveAlert)
    assert a.resolved_at is not None and a.clear_message == "[Zabbix] Service up"

    code, page = call(run, estate.op, "GET", "/events?category=availability")
    assert code == 200 and [e["action"] for e in page] == ["cleared", "alarm", "alarm"]
    code, summ = call(run, estate.op, "GET", "/events/summary")
    assert summ["total"] == 4 and summ["actions"]["cleared"] == 1

    # Rotating the key retires the old one.
    code, rot = call(run, estate.admin, "POST", f"/events/sources/{src['id']}/rotate-key")
    assert rot["api_key"] != key
    assert call(run, None, "POST", "/events/ingest", {"message": "x"}, {"X-API-Key": key})[0] == 401


def test_events_are_append_only(run, estate):
    async def go():
        async with AsyncSessionLocal() as db:
            db.add(Event(source_name="t", severity="warning", category="other", status="problem",
                         message="m", payload={}, action="stored"))
            await db.commit()
        async with AsyncSessionLocal() as db:
            await db.execute(text("UPDATE events SET message = 'changed'"))
            await db.commit()
    with pytest.raises(Exception, match="append-only"):
        run(go())


def test_poll_source_secret_mapping_dedupe_and_errors(run, estate, pubs):
    body = {"name": "Cloud monitor", "kind": "poll", "url": "https://api.example.net/alerts",
            "auth_type": "bearer", "secret": "tok-123", "items_path": "$.data.alerts[*]",
            "mapping": {"message": "$.summary", "severity": "$.sev", "host": "$.target.ip",
                        "external_id": "$.uid"}, "poll_interval_s": 60}
    assert call(run, estate.admin, "POST", "/events/sources", {**body, "url": "ftp://x"})[0] == 422
    code, src = call(run, estate.admin, "POST", "/events/sources", {**body, "name": "CM"})
    assert code == 201 and src["has_secret"] and src["api_key"] is None
    [stored] = rows(run, EventSource, EventSource.name == "CM")
    assert "tok-123" not in stored.secret_encrypted and decrypt_value(stored.secret_encrypted) == "tok-123"
    assert poller.headers_for(stored)["Authorization"] == "Bearer tok-123"
    audit = rows(run, AuditEvent, AuditEvent.object_type == "event_source")
    assert audit and "tok-123" not in json.dumps([a.detail for a in audit])

    payload = {"data": {"alerts": [
        {"uid": "a1", "summary": "High latency to gateway", "sev": "warning",
         "target": {"ip": "10.9.9.9"}},
        {"uid": "a2", "summary": "Certificate expires in 5 days", "sev": "minor"}]}}

    async def fetch(_src):
        return payload
    out = run(poller.poll_source(src["id"], fetcher=fetch))
    assert (out["received"], out["alarmed"], out["duplicates"]) == (2, 2, 0)
    out = run(poller.poll_source(src["id"], fetcher=fetch))
    assert (out["received"], out["alarmed"], out["duplicates"]) == (2, 0, 2)
    cats = {a.message: a.category for a in rows(run, ActiveAlert)}
    assert cats == {"[CM] High latency to gateway": "performance",
                    "[CM] Certificate expires in 5 days": "security"}

    async def broken(_src):
        raise RuntimeError("HTTP 503")
    assert run(poller.poll_source(src["id"], fetcher=broken)) == {"error": "HTTP 503"}
    [s] = rows(run, EventSource, EventSource.name == "CM")
    assert (s.last_status, s.last_error) == ("error", "HTTP 503")


def test_mapping_preview_stores_nothing(run, estate):
    body = {"sample": {"items": [{"t": "Link down Gi0/2", "lvl": "5", "h": "db-01"}]},
            "items_path": "$.items[*]", "mapping": {"message": "$.t", "severity": "$.lvl",
                                                     "host": "$.h"}}
    code, out = call(run, estate.admin, "POST", "/events/test-mapping", body)
    assert code == 200 and out["items"] == 1
    r = out["results"][0]
    assert (r["severity"], r["category"], r["action"], r["device_id"]) == (
        "critical", "availability", "alarm", estate.dev)
    assert rows(run, Event) == [] and rows(run, ActiveAlert) == []

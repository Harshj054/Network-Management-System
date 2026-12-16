"""Summary series, traffic aggregation and rollup admin API (RFP #23, #17)."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text

from app.api.deps import get_current_user
from app.api.routes import metrics as metrics_routes
from app.api.routes import metrics_summary as summary_routes
from app.api.routes import subnet_groups as groups
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.metrics import rollup
from app.metrics.tiers import TIER_5M, floor_to
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.user import User
from app.schemas.subnet_group import EntryIn, GrantAccess, GroupCreate

UTC = timezone.utc
GAP = timedelta(minutes=10)


@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="m-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            operator = User(username="m-op", role="operator", is_active=True,
                            hashed_password=hash_password("Oper-pass-1"))
            pune1 = Device(ip_address="10.7.0.1", hostname="pune-sw1", status="up", location=" Pune ")
            pune2 = Device(ip_address="10.7.0.2", hostname="pune-sw2", status="up", location="pune")
            mum = Device(ip_address="10.8.0.1", hostname="mum-rtr", status="up", location="Mumbai")
            db.add_all([admin, operator, pune1, pune2, mum])
            await db.commit()
            for o in (admin, operator, pune1, pune2, mum):
                await db.refresh(o)
            group = await groups.create_group(
                GroupCreate(name="Pune DC", entries=[EntryIn(value="10.7.0.0/24")],
                            default_password="Temp-pass-1"), db=db, user=admin)
            await groups.grant_access(group.id, GrantAccess(
                username="m-limited", role="operator", access_level="view"), db=db, _=admin)
            limited = (await db.execute(select(User).where(User.username == "m-limited"))).scalar_one()
            return {"admin": admin, "operator": operator, "limited": limited, "group": group.id,
                    "pune1": pune1.id, "pune2": pune2.id, "mum": mum.id}
    return run(go())


def call(run, user, method, path, json_body=None, params=None):
    app = FastAPI()
    app.include_router(summary_routes.router)
    app.include_router(metrics_routes.router)
    app.dependency_overrides[get_current_user] = lambda: user

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.request(method, path, json=json_body, params=params)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


def traffic(run, estate, hours=3):
    """Each device sends a steady 8 Mbit/s in and 4 Mbit/s out on eth0, plus
    a docker bridge that must not count. Rolled up to 5 minutes."""
    now = datetime.now(UTC)
    start = floor_to(now - timedelta(hours=hours), TIER_5M.width)
    rows = []
    for dev in (estate["pune1"], estate["pune2"], estate["mum"]):
        for i in range(hours * 60 * 2 + 1):
            at = start + timedelta(seconds=30 * i)
            for iface, lh in (("eth0", "e0"), ("docker0", "d0")):
                rows.append((at, dev, "if_in_bytes", 30_000_000 * i, {"interface": iface}, lh))
                rows.append((at, dev, "if_out_bytes", 15_000_000 * i, {"interface": iface}, lh))
            rows.append((at, dev, "cpu_utilization", 10 + (i % 3), {}, ""))

    async def go():
        async with AsyncSessionLocal() as db:
            for at, dev, name, v, labels, lh in rows:
                await db.execute(text(
                    "INSERT INTO metrics (timestamp, device_id, metric_name, metric_value, labels, label_hash) "
                    "VALUES (:t, :d, :n, :v, CAST(:l AS jsonb), :h)"),
                    {"t": at, "d": dev, "n": name, "v": v, "l": json.dumps(labels), "h": lh})
            await db.commit()
        await rollup.run_pass(AsyncSessionLocal, now, timedelta(minutes=3), GAP)
    run(go())


def test_series_presets_pick_the_rfp_tiers(run, estate):
    traffic(run, estate)
    code, body = call(run, estate["operator"], "GET", "/metrics/series",
                      params={"device_id": estate["pune1"], "metrics": "cpu_utilization", "preset": "day"})
    assert code == 200 and body["tier"] == "5m" and body["bucket_seconds"] == 300
    (s,) = body["series"]
    p = s["points"][0]
    assert {"avg", "min", "max", "last"} <= set(p) and p["min"] <= p["avg"] <= p["max"]
    code, body = call(run, estate["operator"], "GET", "/metrics/series",
                      params={"device_id": estate["pune1"], "metrics": "cpu_utilization", "preset": "week"})
    assert body["tier"] == "1h" and body["series"]
    code, body = call(run, estate["operator"], "GET", "/metrics/series",
                      params={"device_id": estate["pune1"], "metrics": "if_in_bps", "interface": "eth0",
                              "preset": "year"})
    assert body["tier"] == "1d"
    (s,) = body["series"]
    assert s["labels"] == {"interface": "eth0"}
    assert s["points"][-1]["avg"] == pytest.approx(8_000_000, rel=1e-6)


def test_series_validation_and_scope(run, estate):
    code, _ = call(run, estate["operator"], "GET", "/metrics/series",
                   params={"device_id": estate["pune1"], "metrics": "cpu_utilization", "preset": "decade"})
    assert code == 422
    code, _ = call(run, estate["operator"], "GET", "/metrics/series",
                   params={"device_id": estate["pune1"], "metrics": "proc_mem_kb", "preset": "week"})
    assert code == 422
    # A restricted account cannot see Mumbai at all.
    code, _ = call(run, estate["limited"], "GET", "/metrics/series",
                   params={"device_id": estate["mum"], "metrics": "cpu_utilization", "preset": "day"})
    assert code == 404


def test_aggregate_sums_real_interfaces_by_group_and_location(run, estate):
    traffic(run, estate)
    code, body = call(run, estate["operator"], "GET", "/metrics/aggregate",
                      params={"group_by": "group", "preset": "day"})
    assert code == 200
    (row,) = [r for r in body["rows"] if r["label"] == "Pune DC"]
    # Two devices x 8 Mbit/s on eth0; docker0 does not count.
    assert row["devices"] == 2 and row["in_avg"] == pytest.approx(16_000_000, rel=1e-6)
    assert row["out_max"] == pytest.approx(8_000_000, rel=1e-6)

    code, body = call(run, estate["operator"], "GET", "/metrics/aggregate",
                      params={"group_by": "location", "preset": "day"})
    labels = {r["label"].lower(): r for r in body["rows"]}
    assert set(labels) == {"pune", "mumbai"}                 # " Pune " and "pune" are one place
    assert labels["pune"]["devices"] == 2

    code, body = call(run, estate["operator"], "GET", "/metrics/aggregate",
                      params={"group_by": "interface", "preset": "day"})
    assert {r["label"] for r in body["rows"]} == {"eth0"}
    code, body = call(run, estate["operator"], "GET", "/metrics/aggregate",
                      params={"group_by": "interface", "preset": "day", "interfaces": "gi*"})
    assert body["rows"] == []


def test_aggregate_respects_restricted_scope(run, estate):
    traffic(run, estate)
    code, body = call(run, estate["limited"], "GET", "/metrics/aggregate",
                      params={"group_by": "device", "preset": "day"})
    assert code == 200
    assert {r["device_id"] for r in body["rows"]} == {estate["pune1"], estate["pune2"]}
    code, body = call(run, estate["limited"], "GET", "/metrics/aggregate/series",
                      params={"scope": f"device:{estate['mum']}", "preset": "day"})
    assert code == 404


def test_aggregate_series_for_a_group(run, estate):
    traffic(run, estate)
    code, body = call(run, estate["operator"], "GET", "/metrics/aggregate/series",
                      params={"scope": f"group:{estate['group']}", "preset": "day"})
    assert code == 200 and body["label"] == "Pune DC" and body["devices_with_data"] == 2
    full = [p for p in body["points"] if p["in_bps"]]
    assert full and full[-1]["in_bps"] == pytest.approx(16_000_000, rel=1e-6)
    code, _ = call(run, estate["operator"], "GET", "/metrics/aggregate/series",
                   params={"scope": "planet:earth", "preset": "day"})
    assert code == 422


def test_bandwidth_week_reads_the_summaries(run, estate):
    traffic(run, estate)
    code, body = call(run, estate["operator"], "GET", f"/metrics/bandwidth/{estate['pune1']}",
                      params={"preset": "week"})
    assert code == 200
    assert body["summary"]["tier"] == "1h" and body["summary"]["interface"] == "eth0"
    assert body["summary"]["peak_in_bps"] == pytest.approx(8_000_000, rel=1e-6)
    assert {i["name"] for i in body["interfaces"]} == {"eth0", "docker0"}


def test_rollup_status_and_rebuild_are_admin_only_and_audited(run, estate, monkeypatch):
    queued = []

    class FakeRedis:
        async def rpush(self, key, value):
            queued.append((key, json.loads(value)))

        async def get(self, key):
            return None

        async def aclose(self):
            pass
    monkeypatch.setattr(summary_routes.aioredis, "from_url", lambda *a, **k: FakeRedis())

    code, _ = call(run, estate["operator"], "GET", "/metrics/rollup-status")
    assert code == 403
    code, body = call(run, estate["admin"], "GET", "/metrics/rollup-status")
    assert code == 200
    assert {t["tier"] for t in body["tiers"]} == {"raw", "5m", "1h", "1d"}
    assert {t["tier"]: t["retention_days"] for t in body["tiers"]}["5m"] == 35
    assert body["raw_partitions"] >= 1

    code, _ = call(run, estate["operator"], "POST", "/metrics/rollups/rebuild",
                   json_body={"start": "2026-11-01T00:00:00+05:30", "end": "2026-11-02T00:00:00+05:30"})
    assert code == 403
    code, _ = call(run, estate["admin"], "POST", "/metrics/rollups/rebuild",
                   json_body={"start": "2026-11-02T00:00:00+05:30", "end": "2026-11-01T00:00:00+05:30"})
    assert code == 422
    code, body = call(run, estate["admin"], "POST", "/metrics/rollups/rebuild",
                      json_body={"start": "2026-11-01T00:00:00+05:30", "end": "2026-11-02T00:00:00+05:30"})
    assert code == 202 and queued and queued[0][0] == rollup.REBUILD_QUEUE
    assert queued[0][1]["requested_by"] == "m-admin"

    async def events():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(AuditEvent).where(
                AuditEvent.action == "metrics.rollup_rebuild"))).scalars().all()
    (ev,) = run(events())
    assert ev.detail["start"].startswith("2026-10-31T18:30")

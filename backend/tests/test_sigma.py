"""Statistical (sigma) thresholds (Task 4.2, RFP #7): baselines per hour of
week or rolling, set and reset points with polarity, evaluation through K1,
the chart band and the API."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text

from app.alarms import baseline as B
from app.alarms.contract import label_hash
from app.api.deps import get_current_user
from app.api.routes import baselines as routes
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.active_alert import ActiveAlert
from app.models.baseline import BaselineProfile, MetricBaseline
from app.models.device import Device
from app.models.metric import Metric
from app.models.user import User

NOW = datetime.now(timezone.utc).replace(minute=30, second=0, microsecond=0)


def P(**kw):
    base = dict(polarity="rising", sigma_set=3.0, sigma_reset=1.0, min_stddev=0.0)
    return SimpleNamespace(**{**base, **kw})


def test_set_reset_and_polarity():
    up = P()
    assert B.judge(up, 131, 100, 10, False) == "set"            # > mean + 3σ
    assert B.judge(up, 125, 100, 10, False) == "hold"
    assert B.judge(up, 125, 100, 10, True) == "hold"            # between reset and set
    assert B.judge(up, 109, 100, 10, True) == "reset"           # ≤ mean + 1σ
    assert B.judge(up, 10, 100, 10, False) == "hold"            # falling ignored
    down = P(polarity="falling")
    assert B.judge(down, 69, 100, 10, False) == "set"
    assert B.judge(down, 131, 100, 10, False) == "hold"
    both = P(polarity="both")
    assert B.judge(both, 69, 100, 10, False) == B.judge(both, 131, 100, 10, False) == "set"
    # A flat history does not make every wobble an anomaly.
    assert B.judge(P(min_stddev=5), 112, 100, 0, False) == "hold"


def test_hour_of_week_slots_are_ist():
    # The UTC hour 18:00–19:00 on Sunday is centred on Monday 00:00 IST.
    assert B.slot_of(datetime(2026, 11, 29, 18, 5, tzinfo=timezone.utc), "hour_of_week") == 0
    assert B.slot_of(datetime(2026, 11, 29, 18, 55, tzinfo=timezone.utc), "hour_of_week") == 0
    assert B.slot_of(datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc), "hour_of_week") == 5 * 24 + 12
    assert B.slot_of(NOW, "rolling") == -1
    assert B.slot_text(0) == "Mon 00:00 IST"


@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="s-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="s-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            d = Device(ip_address="10.8.0.1", hostname="db-01", status="up")
            db.add_all([admin, op, d])
            await db.commit()
            for o in (admin, op, d):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, dev=d.id)
    return run(go())


LABELS = {"interface": "Gi0/1"}


def history(run, dev, *, weeks=7, wobble=(-2, 2)):
    """Hourly rollups: 100 ± 2 in this hour of the week for `weeks` weeks,
    10 in the hours either side."""
    async def go():
        async with AsyncSessionLocal() as db:
            lh = label_hash(LABELS)
            for w in range(1, weeks + 1):
                slot_hour = NOW.replace(minute=0) - timedelta(weeks=w)
                for off, v in ((-1, 10.0), (0, 100 + wobble[w % 2]), (1, 10.0)):
                    b = slot_hour + timedelta(hours=off)
                    await db.execute(text(
                        "INSERT INTO metric_rollups_1h (bucket, device_id, metric_name, label_hash,"
                        " labels, samples, avg, min, max, last, last_at) VALUES (:b, :d, 'if_in_mbps',"
                        " :h, CAST(:l AS jsonb), 120, :v, :v, :v, :v, :b) ON CONFLICT DO NOTHING"),
                        {"b": b, "d": dev, "h": lh, "l": '{"interface": "Gi0/1"}', "v": v})
            await db.commit()
    run(go())


def profile(run, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            p = BaselineProfile(**{"name": "uplink", "metric_name": "if_in_mbps",
                                   "lookback_days": 60, "resolution": "1h", "min_samples": 2,
                                   "sigma_set": 3.0, "sigma_reset": 1.0, "severity": "major",
                                   **kw})
            db.add(p)
            await db.commit()
            return p.id
    return run(go())


def now_value(run, dev, v, at):
    async def go():
        async with AsyncSessionLocal() as db:
            db.add(Metric(timestamp=at - timedelta(minutes=1), device_id=dev,
                          metric_name="if_in_mbps", label_hash=label_hash(LABELS),
                          metric_value=v, labels=LABELS))
            await db.commit()
    run(go())


def evaluate(run, pid, at):
    async def go():
        async with AsyncSessionLocal() as db:
            p = await db.get(BaselineProfile, pid)
            s = await B.evaluate(db, p, at=at)
            await db.commit()
            return s
    return run(go())


def alarms(run):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(ActiveAlert).where(
                ActiveAlert.source == "baseline"))).scalars().all()
    return run(go())


def test_baselines_are_cached_per_hour_of_week(run, estate):
    history(run, estate.dev)
    pid = profile(run)

    async def go():
        async with AsyncSessionLocal() as db:
            p = await db.get(BaselineProfile, pid)
            n = await B.compute(db, p, at=NOW)
            await db.commit()
            rows = (await db.execute(select(MetricBaseline).where(
                MetricBaseline.slot == B.slot_of(NOW, "hour_of_week")))).scalars().all()
            return n, rows
    n, [row] = run(go())
    assert n > 1 and row.labels == LABELS and row.samples == 7
    assert row.mean == pytest.approx(100 + (4 * 2 - 3 * 2) / 7, abs=0.01)
    assert row.stddev == pytest.approx(2.14, abs=0.01)


def test_rolling_profile_has_one_slot(run, estate):
    history(run, estate.dev, weeks=2)
    pid = profile(run, method="rolling", name="rolling")

    async def go():
        async with AsyncSessionLocal() as db:
            p = await db.get(BaselineProfile, pid)
            await B.compute(db, p, at=NOW)
            await db.commit()
            return (await db.execute(select(MetricBaseline.slot))).scalars().all()
    assert run(go()) == [-1]


def test_set_hold_and_reset_through_k1(run, estate):
    history(run, estate.dev)
    pid = profile(run)
    now_value(run, estate.dev, 120, NOW)                          # z ≈ +9
    assert evaluate(run, pid, NOW)["raised"] == 1
    [a] = alarms(run)
    assert a.severity == "major" and a.device_id == estate.dev and a.labels == LABELS
    assert "above its usual" in a.message and "± 3σ" in a.message
    # The current value is the mean of the raw samples over one resolution
    # span (an hour here), so recovery shows as that mean comes down.
    later = NOW + timedelta(minutes=5)
    now_value(run, estate.dev, 104.5, later)                      # mean 112.25: still set
    s = evaluate(run, pid, later)
    assert (s["raised"], s["cleared"]) == (0, 0) and alarms(run)[0].resolved_at is None
    later2 = NOW + timedelta(minutes=10)
    now_value(run, estate.dev, 80, later2)                        # mean 101.5: inside +1σ
    assert evaluate(run, pid, later2)["cleared"] == 1
    [a] = alarms(run)
    assert a.resolved_at is not None and "back to 101.5" in a.clear_message


def test_a_series_without_data_keeps_its_alarm(run, estate):
    history(run, estate.dev)
    pid = profile(run)
    now_value(run, estate.dev, 150, NOW)
    evaluate(run, pid, NOW)
    assert evaluate(run, pid, NOW + timedelta(minutes=20))["cleared"] == 0
    assert alarms(run)[0].resolved_at is None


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


def test_api_validation_recompute_band_and_delete(run, estate, no_redis):
    history(run, estate.dev)
    body = {"name": "Uplink sigma", "metric_name": "if_in_mbps", "target_pattern": "Gi0/*",
            "lookback_days": 60, "resolution": "1h", "min_samples": 2, "sigma_set": 3,
            "sigma_reset": 1, "polarity": "both", "evaluate_every_s": 300}
    assert call(run, estate.op, "POST", "/baselines", body)[0] == 403
    assert call(run, estate.admin, "POST", "/baselines", {**body, "sigma_reset": 4})[0] == 422
    assert call(run, estate.admin, "POST", "/baselines", {**body, "resolution": "15m"})[0] == 422
    code, p = call(run, estate.admin, "POST", "/baselines", body)
    assert code == 201 and p["scope_label"] == "All devices"
    code, r = call(run, estate.admin, "POST", f"/baselines/{p['id']}/recompute")
    assert code == 200 and r["series"] == 1
    lh = label_hash(LABELS)
    code, band = call(run, estate.op, "GET",
                      f"/baselines/band?device_id={estate.dev}&metric_name=if_in_mbps"
                      f"&label_hash={lh}&hours=170")
    assert code == 200 and band["profile_id"] == p["id"] and band["points"]
    pt = next(x for x in band["points"] if x["mean"] > 50)
    assert pt["lower"] < pt["reset_lower"] < pt["mean"] < pt["reset_upper"] < pt["upper"]
    code, series = call(run, estate.op, "GET", f"/baselines/device/{estate.dev}")
    assert series[0]["labels"] == LABELS
    assert call(run, estate.admin, "DELETE", f"/baselines/{p['id']}")[0] == 204

    async def left():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(MetricBaseline))).scalars().all()
    assert run(left()) == []

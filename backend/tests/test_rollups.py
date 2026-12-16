"""Metric rollups (RFP #23): summaries, counter rates, tiers, stitching,
retention and partitions. Runs against the real test database, which the
migrations have partitioned like production."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.core.database import AsyncSessionLocal
from app.metrics import rollup
from app.metrics.query import merge, series_rows
from app.metrics.rates import COUNTER32_MAX
from app.metrics.tiers import (
    IST, TIER_1D, TIER_1H, TIER_5M, floor_to, is_rolled_up, pick_tier, raw_sources,
)

UTC = timezone.utc
# 10:00 IST on a past day: inside the migration's first (legacy) partition.
T0 = datetime(2026, 11, 20, 10, 0, tzinfo=IST)
GAP = timedelta(minutes=10)
IFACE = {"interface": "Gi0/1"}


def insert(run, rows):
    """rows: (at, device_id, metric, value, labels, label_hash)"""
    async def go():
        async with AsyncSessionLocal() as db:
            for at, dev, name, value, labels, lh in rows:
                await db.execute(text(
                    "INSERT INTO metrics (timestamp, device_id, metric_name, metric_value, labels, label_hash) "
                    "VALUES (:t, :d, :n, :v, CAST(:l AS jsonb), :h)"),
                    {"t": at, "d": dev, "n": name, "v": value, "l": json.dumps(labels), "h": lh})
            await db.commit()
    run(go())


def fetch(run, table, where="TRUE", params=None):
    async def go():
        async with AsyncSessionLocal() as db:
            return [dict(r._mapping) for r in (await db.execute(text(
                f"SELECT * FROM {table} WHERE {where} ORDER BY device_id, metric_name, label_hash, bucket"),
                params or {})).all()]
    return run(go())


def roll(run, tier, start, end, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            n = await rollup.roll_range(db, tier, start, end, GAP, **kw)
            await db.commit()
            return n
    return run(go())


def set_done(run, tier, at):
    async def go():
        async with AsyncSessionLocal() as db:
            await rollup.set_done(db, tier, at)
            await db.commit()
    run(go())


# ── Pure helpers ──────────────────────────────────────────────────────────

def test_buckets_are_aligned_to_ist():
    # 19:00 UTC is 00:30 IST the next day: that IST day began at 18:30 UTC.
    assert floor_to(datetime(2026, 12, 5, 19, 0, tzinfo=UTC), timedelta(days=1)) == \
        datetime(2026, 12, 5, 18, 30, tzinfo=UTC)
    # Hours are IST hours: 10:10 UTC is 15:40 IST, whose hour began 09:30 UTC.
    assert floor_to(datetime(2026, 12, 5, 10, 10, tzinfo=UTC), timedelta(hours=1)) == \
        datetime(2026, 12, 5, 9, 30, tzinfo=UTC)
    assert floor_to(datetime(2026, 12, 5, 10, 7, 59, tzinfo=UTC), timedelta(minutes=5)) == \
        datetime(2026, 12, 5, 10, 5, tzinfo=UTC)


def test_what_is_rolled_up():
    assert is_rolled_up("cpu_utilization") and is_rolled_up("storage_used_pct")
    assert is_rolled_up("if_in_bps") and is_rolled_up("if_out_util_pct")
    for name in ("if_in_bytes", "if_speed_bps", "storage_total_bytes", "proc_mem_kb", "proc_cpu_time"):
        assert not is_rolled_up(name), name
    assert raw_sources("if_in_util_pct") == ("if_in_bytes", "if_speed_bps")


def test_tier_choice_for_free_ranges():
    now = datetime(2026, 12, 5, tzinfo=UTC)
    assert pick_tier(now - timedelta(hours=6), now) == "raw"
    assert pick_tier(now - timedelta(hours=24), now) == "5m"
    assert pick_tier(now - timedelta(days=30), now) == "1h"
    assert pick_tier(now - timedelta(days=365), now) == "1d"


def test_partitions_to_drop_respects_cutoff():
    P = rollup.Partition
    d = datetime(2026, 12, 1, tzinfo=IST)
    parts = [P("metrics_legacy", None, d), P("metrics_p20261201", d, d + timedelta(days=1)),
             P("metrics_default", None, None, default=True)]
    assert [p.name for p in rollup.partitions_to_drop(parts, d)] == ["metrics_legacy"]
    assert [p.name for p in rollup.partitions_to_drop(parts, d + timedelta(hours=23))] == ["metrics_legacy"]
    assert len(rollup.partitions_to_drop(parts, d + timedelta(days=1))) == 2


def test_raw_is_never_dropped_before_it_is_summarised(monkeypatch):
    monkeypatch.setenv("METRICS_RETENTION_RAW_DAYS", "30")
    now = datetime(2026, 12, 5, tzinfo=UTC)
    assert rollup.raw_cutoff(now, None) is None
    assert rollup.raw_cutoff(now, now) == now - timedelta(days=30)
    behind = now - timedelta(days=40)
    assert rollup.raw_cutoff(now, behind) == behind


def test_merge_weights_partial_buckets():
    from app.metrics.query import Row
    b = T0
    a = Row(b, 1, "cpu_utilization", "", {}, 3, 10.0, 5.0, 20.0, 12.0, b + timedelta(minutes=10))
    c = Row(b, 1, "cpu_utilization", "", {}, 1, 50.0, 50.0, 50.0, 50.0, b + timedelta(minutes=50))
    (m,) = merge([a, c])
    assert m.samples == 4 and m.avg == pytest.approx(20.0)
    assert (m.min, m.max, m.last) == (5.0, 50.0, 50.0)


# ── Summarising raw samples ───────────────────────────────────────────────

def test_gauges_keep_avg_min_max_last(run):
    vals = [10.0, 40.0, 25.0, 98.0, 30.0]
    insert(run, [(T0 + timedelta(seconds=30 * i), 1, "cpu_utilization", v, {}, "") for i, v in enumerate(vals)])
    roll(run, TIER_5M, T0, T0 + timedelta(minutes=5))
    (r,) = fetch(run, "metric_rollups_5m")
    assert r["bucket"] == T0 and r["samples"] == 5
    assert r["avg"] == pytest.approx(sum(vals) / 5)
    assert (r["min"], r["max"], r["last"]) == (10.0, 98.0, 30.0)


def test_processes_and_constants_are_not_summarised(run):
    insert(run, [
        (T0, 1, "proc_mem_kb", 100, {"pid": "1"}, "p1"),
        (T0, 1, "storage_total_bytes", 1e9, {"mount": "/"}, "m1"),
        (T0, 1, "if_speed_bps", 1e9, IFACE, "i1"),
        (T0, 1, "storage_used_pct", 50, {"mount": "/"}, "m1"),
    ])
    roll(run, TIER_5M, T0, T0 + timedelta(minutes=5))
    assert [r["metric_name"] for r in fetch(run, "metric_rollups_5m")] == ["storage_used_pct"]


def test_counters_become_rates_with_wraps_and_utilisation(run):
    # 30 s apart. 1 MB per interval = 266 666 bit/s; the third interval
    # wraps a 32-bit counter, the rate must be the same.
    start = COUNTER32_MAX - 1_500_000
    values = [start, start + 1_000_000, start + 2_000_000 - COUNTER32_MAX, start + 3_000_000 - COUNTER32_MAX]
    rows = [(T0 + timedelta(seconds=30 * i), 1, "if_in_bytes", v, IFACE, "i1") for i, v in enumerate(values)]
    rows += [(T0 + timedelta(seconds=30 * i), 1, "if_speed_bps", 1_000_000, IFACE, "i1") for i in range(4)]
    insert(run, rows)
    roll(run, TIER_5M, T0, T0 + timedelta(minutes=5))
    by = {r["metric_name"]: r for r in fetch(run, "metric_rollups_5m")}
    bps = by["if_in_bps"]
    assert bps["samples"] == 3                     # first sample has nothing before it
    assert bps["min"] == pytest.approx(8e6 / 30) and bps["max"] == pytest.approx(8e6 / 30)
    assert bps["labels"] == IFACE
    util = by["if_in_util_pct"]
    assert util["avg"] == pytest.approx(min(8e6 / 30 / 1e6 * 100, 100))


def test_rates_reach_back_across_the_bucket_edge(run):
    insert(run, [
        (T0 - timedelta(seconds=30), 1, "if_out_bytes", 0, IFACE, "i1"),
        (T0 + timedelta(seconds=0), 1, "if_out_bytes", 3_750_000, IFACE, "i1"),
    ])
    roll(run, TIER_5M, T0, T0 + timedelta(minutes=5))
    (r,) = [x for x in fetch(run, "metric_rollups_5m") if x["metric_name"] == "if_out_bps"]
    assert r["avg"] == pytest.approx(1_000_000)


def test_reboots_and_gaps_give_no_rate(run):
    insert(run, [
        # A reset that would imply 2^64-ish traffic: dropped.
        (T0, 1, "if_in_bytes", 5e12, IFACE, "i1"),
        (T0 + timedelta(seconds=30), 1, "if_in_bytes", 1_000, IFACE, "i1"),
        # A sample after a 20-minute outage: not differenced.
        (T0 + timedelta(minutes=21), 1, "if_in_bytes", 2_000, IFACE, "i1"),
    ])
    roll(run, TIER_5M, T0, T0 + timedelta(minutes=25))
    assert [r for r in fetch(run, "metric_rollups_5m") if r["metric_name"] == "if_in_bps"] == []


def test_rolling_twice_changes_nothing(run):
    insert(run, [(T0 + timedelta(seconds=30 * i), 2, "memory_utilization", 40 + i, {}, "") for i in range(10)])
    roll(run, TIER_5M, T0, T0 + timedelta(minutes=5))
    first = fetch(run, "metric_rollups_5m")
    roll(run, TIER_5M, T0, T0 + timedelta(minutes=5))
    assert fetch(run, "metric_rollups_5m") == first


def test_hourly_is_weighted_and_daily_is_an_ist_day(run):
    # Two 5-minute buckets: 1 sample at 100, 9 samples at 0 -> hourly avg 10.
    insert(run, [(T0, 3, "cpu_utilization", 100, {}, "")])
    insert(run, [(T0 + timedelta(minutes=5, seconds=20 * i), 3, "cpu_utilization", 0, {}, "") for i in range(9)])
    roll(run, TIER_5M, T0, T0 + timedelta(minutes=10))
    roll(run, TIER_1H, T0, T0 + timedelta(hours=1))
    (h,) = fetch(run, "metric_rollups_1h")
    assert h["samples"] == 10 and h["avg"] == pytest.approx(10.0)
    assert (h["min"], h["max"]) == (0.0, 100.0)
    day = datetime(2026, 11, 20, tzinfo=IST)
    roll(run, TIER_1D, day, day + timedelta(days=1))
    (d,) = fetch(run, "metric_rollups_1d")
    assert d["bucket"] == day and d["bucket"].astimezone(UTC).hour == 18   # 00:00 IST


def test_a_pass_backfills_then_folds_in_late_samples(run):
    insert(run, [(T0 + timedelta(minutes=m), 4, "cpu_utilization", 10, {}, "") for m in range(0, 120, 1)])
    now = T0 + timedelta(hours=3)
    res = run(rollup.run_pass(AsyncSessionLocal, now, timedelta(minutes=3), GAP))
    assert res.done_until["5m"] == floor_to(now - timedelta(minutes=3), TIER_5M.width)
    assert res.done_until["1h"] == floor_to(res.done_until["5m"], TIER_1H.width)
    assert len(fetch(run, "metric_rollups_5m")) == 24
    assert len(fetch(run, "metric_rollups_1h")) == 2
    # A sample that arrives late, inside the last bucket already rolled,
    # is picked up by the next pass's redo of that bucket.
    last = res.done_until["5m"] - TIER_5M.width
    insert(run, [(last + timedelta(seconds=10), 4, "cpu_utilization", 90, {}, "")])
    run(rollup.run_pass(AsyncSessionLocal, now + timedelta(minutes=5), timedelta(minutes=3), GAP))
    (r,) = fetch(run, "metric_rollups_5m", "bucket = :b", {"b": last})
    assert r["max"] == 90.0


def test_rebuild_replaces_and_clamps_to_its_source(run):
    insert(run, [(T0 + timedelta(seconds=30 * i), 5, "cpu_utilization", 20, {}, "") for i in range(10)])
    run(rollup.run_pass(AsyncSessionLocal, T0 + timedelta(hours=2), timedelta(minutes=3), GAP))
    # Tamper with a stored bucket, then rebuild the range from raw.
    async def tamper():
        async with AsyncSessionLocal() as db:
            await db.execute(text("UPDATE metric_rollups_5m SET avg = 999"))
            await db.commit()
    run(tamper())
    out = run(rollup.rebuild(AsyncSessionLocal, T0 - timedelta(days=60), T0 + timedelta(hours=1), GAP))
    assert out["5m"] > 0
    assert {r["avg"] for r in fetch(run, "metric_rollups_5m")} == {20.0}


# ── Reading: stitching tiers for charts ───────────────────────────────────

def test_series_stitches_stored_rows_with_a_live_tail(run):
    # Two hours of data; the hourly tier is rolled only for the first hour,
    # the 5-minute tier for 90 minutes. The second hour must still be whole.
    insert(run, [(T0 + timedelta(minutes=m), 6, "cpu_utilization", 50, {}, "") for m in range(120)])
    roll(run, TIER_5M, T0, T0 + timedelta(minutes=90))
    set_done(run, TIER_5M, T0 + timedelta(minutes=90))
    roll(run, TIER_1H, T0, T0 + timedelta(hours=1))
    set_done(run, TIER_1H, T0 + timedelta(hours=1))

    async def go():
        async with AsyncSessionLocal() as db:
            return await series_rows(db, "1h", T0, T0 + timedelta(hours=2), device_ids=[6],
                                     metric_names=["cpu_utilization"])
    rows = run(go())
    assert [r.bucket for r in rows] == [T0, T0 + timedelta(hours=1)]
    assert [r.samples for r in rows] == [60, 60]


# ── Partitions ────────────────────────────────────────────────────────────

def test_new_partitions_take_over_rows_from_default(run):
    far = datetime.now(UTC) + timedelta(days=40)
    day = floor_to(far, timedelta(days=1))
    name = "metrics_p" + day.astimezone(IST).strftime("%Y%m%d")
    insert(run, [(day + timedelta(hours=1), 7, "cpu_utilization", 1, {}, "")])
    run(rollup.ensure_partitions(AsyncSessionLocal, day, days=0))

    async def where():
        async with AsyncSessionLocal() as db:
            return (await db.execute(text(
                "SELECT tableoid::regclass::text FROM metrics WHERE device_id = 7"))).scalar()
    assert run(where()) == name


def test_purging_a_device_touches_only_its_rows_in_every_partition(run):
    # Rows in two different partitions (the legacy one and a future day),
    # for the purged device and a neighbour. A ctid-based delete would hit
    # the neighbour's rows that share a position in another partition.
    future = floor_to(datetime.now(UTC) + timedelta(days=2), timedelta(days=1)) + timedelta(hours=1)
    rows = []
    for dev in (8, 9):
        rows += [(T0, dev, "cpu_utilization", 1, {}, ""), (future, dev, "cpu_utilization", 1, {}, "")]
    insert(run, rows)
    roll(run, TIER_5M, T0, T0 + timedelta(minutes=5))
    from app.core.metric_purge import purge_device_metrics
    run(purge_device_metrics([9]))

    async def left():
        async with AsyncSessionLocal() as db:
            raw = (await db.execute(text("SELECT device_id, count(*) FROM metrics GROUP BY 1 ORDER BY 1"))).all()
            summ = (await db.execute(text("SELECT DISTINCT device_id FROM metric_rollups_5m"))).scalars().all()
            return [tuple(r) for r in raw], summ
    raw, summ = run(left())
    assert raw == [(8, 2)] and summ == [8]


def test_tier_retention_deletes_only_expired_buckets(run, monkeypatch):
    monkeypatch.setenv("METRICS_RETENTION_5M_DAYS", "35")
    now = datetime(2026, 12, 5, tzinfo=UTC)

    async def seed():
        async with AsyncSessionLocal() as db:
            for age in (40, 36, 1):
                await db.execute(text(
                    "INSERT INTO metric_rollups_5m (bucket, device_id, metric_name, label_hash, labels, "
                    "samples, avg, min, max, last, last_at) VALUES (:b, 1, 'cpu_utilization', '', '{}', "
                    "1, 1, 1, 1, 1, :b)"), {"b": now - timedelta(days=age)})
            await db.commit()
    run(seed())
    # No 5-minute progress recorded, so raw retention must not run at all.
    out = run(rollup.apply_retention(AsyncSessionLocal, now))
    assert out["5m"] == 2 and out["raw_rows"] == 0 and out["dropped_partitions"] == []
    left = fetch(run, "metric_rollups_5m")
    assert [r["bucket"] for r in left] == [now - timedelta(days=1)]

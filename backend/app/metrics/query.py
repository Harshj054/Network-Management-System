"""Reading summary series for charts.

A tier only reaches as far as the worker has rolled it -- the 1-day tier
stops at the last IST midnight, the 5-minute one a few minutes ago. The end
of a chart is therefore stitched together:

    [start, done(tier))        stored rows of the tier
    [done(tier), done(5m))     5-minute rows, binned to the tier on the fly
    [done(5m), end)            raw samples, binned to the tier on the fly

A bucket split across two sources is merged, weighting each part's average
by its sample count, so the last day of a yearly chart is a real (partial)
day and not missing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.metrics import rollup_sql
from app.metrics.rates import RATE_PARAMS
from app.metrics.tiers import (
    COUNTER_RATES, DERIVED, ORIGIN, TIER_5M, TIER_BY_KEY, TIERS, floor_to, raw_sources,
)

RAW_BUCKET = timedelta(minutes=1)
DEFAULT_GAP = timedelta(minutes=10)


@dataclass
class Row:
    bucket: datetime
    device_id: int
    metric_name: str
    label_hash: str
    labels: dict
    samples: int
    avg: float
    min: float
    max: float
    last: float
    last_at: datetime

    @property
    def key(self):
        return (self.device_id, self.metric_name, self.label_hash, self.bucket)


def merge(rows) -> list[Row]:
    """Combine rows describing the same bucket of the same series."""
    out: dict[tuple, Row] = {}
    for r in rows:
        cur = out.get(r.key)
        if cur is None:
            out[r.key] = r
            continue
        n = cur.samples + r.samples
        newer = r if r.last_at >= cur.last_at else cur
        out[r.key] = Row(
            bucket=r.bucket, device_id=r.device_id, metric_name=r.metric_name,
            label_hash=r.label_hash, labels=newer.labels, samples=n,
            avg=(cur.avg * cur.samples + r.avg * r.samples) / n if n else cur.avg,
            min=min(cur.min, r.min), max=max(cur.max, r.max),
            last=newer.last, last_at=newer.last_at,
        )
    return sorted(out.values(), key=lambda r: (r.device_id, r.metric_name, r.label_hash, r.bucket))


async def tier_state(db: AsyncSession) -> dict[str, datetime | None]:
    rows = (await db.execute(text("SELECT tier, done_until FROM metric_rollup_state"))).all()
    state = {t.key: None for t in TIERS}
    state.update({k: v for k, v in rows})
    return state


def _params(start, end, width, device_ids, metric_names, label_hashes, gap=DEFAULT_GAP) -> dict:
    return {
        "start": start, "end": end, "width": width, "origin": ORIGIN, "gap": gap,
        "device_ids": list(device_ids) if device_ids is not None else None,
        "metric_names": list(metric_names) if metric_names is not None else None,
        "label_hashes": list(label_hashes) if label_hashes is not None else None,
        **RATE_PARAMS,
    }


def _rows(result) -> list[Row]:
    return [Row(*r) for r in result.all()]


async def from_raw(db, start, end, width, *, device_ids=None, metric_names=None,
                   label_hashes=None, gap=DEFAULT_GAP) -> list[Row]:
    """Summaries computed straight from raw samples. `metric_names` are
    rollup names (cpu_utilization, if_in_bps, ...); None means all."""
    if start >= end:
        return []
    gauges = counters = None
    if metric_names is not None:
        gauges = [n for n in metric_names if n not in DERIVED]
        counters = sorted({s for n in metric_names if n in DERIVED
                           for s in raw_sources(n) if s in COUNTER_RATES})
    out: list[Row] = []
    if gauges is None or gauges:
        out += _rows(await db.execute(text(rollup_sql.RAW_GAUGES), _params(
            start, end, width, device_ids, gauges, label_hashes)))
    if counters is None or counters:
        rows = _rows(await db.execute(text(rollup_sql.RAW_COUNTERS), _params(
            start, end, width, device_ids, counters, label_hashes, gap)))
        if metric_names is not None:
            rows = [r for r in rows if r.metric_name in metric_names]
        out += rows
    return out


async def from_tier(db, table, start, end, width, *, device_ids=None, metric_names=None,
                    label_hashes=None) -> list[Row]:
    if start >= end:
        return []
    return _rows(await db.execute(text(rollup_sql.from_tier(table)), _params(
        start, end, width, device_ids, metric_names, label_hashes)))


async def series_rows(db: AsyncSession, tier: str, start: datetime, end: datetime, *,
                      device_ids=None, metric_names=None, label_hashes=None,
                      gap=DEFAULT_GAP, raw_tail: bool = True) -> list[Row]:
    """Every bucket of `tier` between start and end, stitched as described
    above. `tier` may be "raw" (one-minute buckets straight from samples)."""
    kw = {"device_ids": device_ids, "metric_names": metric_names, "label_hashes": label_hashes}
    if tier == "raw":
        return merge(await from_raw(db, start, end, RAW_BUCKET, gap=gap, **kw))

    t = TIER_BY_KEY[tier]
    start = floor_to(start, t.width)
    state = await tier_state(db)
    done = state.get(tier) or start
    done5 = state.get("5m") or start
    split = min(max(done, start), end)

    rows = await from_tier(db, t.table, start, split, t.width, **kw)
    if t.key != TIER_5M.key:
        mid_end = min(max(done5, split), end)
        rows += await from_tier(db, TIER_5M.table, split, mid_end, t.width, **kw)
        split = mid_end
    if raw_tail and split < end:
        rows += await from_raw(db, split, end, t.width, gap=gap, **kw)
    return merge(rows)


async def label_hashes_for(db: AsyncSession, device_id: int, key: str, value: str) -> list[str]:
    """The label_hash(es) of one interface or mount, by name. Looked up in
    the newest data first, then the summaries, so a renamed or removed
    interface can still be charted from its history."""
    for sql in (
        "SELECT DISTINCT label_hash FROM metrics WHERE device_id = :d "
        "AND timestamp > now() - interval '2 hours' AND labels->>:k = :v",
        "SELECT DISTINCT label_hash FROM metric_rollups_1h WHERE device_id = :d AND labels->>:k = :v",
        "SELECT DISTINCT label_hash FROM metric_rollups_1d WHERE device_id = :d AND labels->>:k = :v",
    ):
        found = [r[0] for r in (await db.execute(text(sql), {"d": device_id, "k": key, "v": value})).all()]
        if found:
            return found
    return []


async def earliest(db: AsyncSession, tier: str) -> datetime | None:
    if tier == "raw":
        return (await db.execute(text("SELECT min(timestamp) FROM metrics"))).scalar()
    table = TIER_BY_KEY[tier].table
    return (await db.execute(text(f"SELECT min(bucket) FROM {table}"))).scalar()

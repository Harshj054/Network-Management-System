"""The rollup worker's work: summarise, keep partitions ready, apply retention.

Everything here is idempotent. A pass that dies half-way is simply re-run;
`metric_rollup_state.done_until` only moves forward in the same
transaction as the rows it covers.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.metrics import rollup_sql
from app.metrics.query import DEFAULT_GAP, _params
from app.metrics.tiers import (
    IST, TIER_1D, TIER_1H, TIER_5M, TIER_BY_KEY, TIERS, Tier, ceil_to, floor_to,
    ist_midnight, raw_retention_days,
)

log = logging.getLogger("nms.rollup")

STATUS_KEY = "rollup:status"
REBUILD_QUEUE = "rollup:rebuild"
REBUILD_LAST_KEY = "rollup:rebuild:last"

# How much is summarised per transaction: short enough not to hold locks
# for long, long enough that a backfill is not a million tiny statements.
SLICE = {"5m": timedelta(hours=1), "1h": timedelta(days=1), "1d": timedelta(days=31)}
MIN_GRACE = timedelta(minutes=3)
MAX_GRACE = timedelta(hours=6)
PARTITION_DAYS_AHEAD = 7
RETENTION_BATCH = 50_000
RETENTION_MAX_BATCHES = 40


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class PassResult:
    rows: dict = field(default_factory=dict)
    done_until: dict = field(default_factory=dict)


# ── State ───────────────────────────────────────────────────────────────────

async def get_done(db: AsyncSession, tier: Tier) -> datetime | None:
    return (await db.execute(text(
        "SELECT done_until FROM metric_rollup_state WHERE tier = :t"), {"t": tier.key})).scalar()


async def set_done(db: AsyncSession, tier: Tier, at: datetime) -> None:
    await db.execute(text("""
        INSERT INTO metric_rollup_state (tier, done_until, updated_at) VALUES (:t, :d, now())
        ON CONFLICT (tier) DO UPDATE SET done_until = EXCLUDED.done_until, updated_at = now()
    """), {"t": tier.key, "d": at})


async def oldest_source(db: AsyncSession, tier: Tier) -> datetime | None:
    if tier.source == "raw":
        return (await db.execute(text("SELECT min(timestamp) FROM metrics"))).scalar()
    src = TIER_BY_KEY[tier.source]
    return (await db.execute(text(f"SELECT min(bucket) FROM {src.table}"))).scalar()


# ── Summarising ─────────────────────────────────────────────────────────────

async def roll_range(db: AsyncSession, tier: Tier, start: datetime, end: datetime,
                     gap: timedelta = DEFAULT_GAP, *, replace: bool = False) -> int:
    """Summarise [start, end) of `tier` from its source. Both ends must be on
    bucket boundaries. `replace` deletes the range first (a rebuild), so
    buckets whose source rows are gone do not linger."""
    params = _params(start, end, tier.width, None, None, None, gap)
    if replace:
        await db.execute(text(f"DELETE FROM {tier.table} WHERE bucket >= :start AND bucket < :end"),
                         {"start": start, "end": end})
    if tier.source == "raw":
        sqls = (rollup_sql.RAW_GAUGES, rollup_sql.RAW_COUNTERS)
    else:
        sqls = (rollup_sql.from_tier(TIER_BY_KEY[tier.source].table),)
    written = 0
    for sql in sqls:
        result = await db.execute(text(rollup_sql.upsert(tier.table, sql)), params)
        written += result.rowcount or 0
    return written


def ready_until(tier: Tier, now: datetime, grace: timedelta,
                source_done: datetime | None) -> datetime | None:
    """The end of the last bucket that can be summarised now: complete, and
    past the grace period in which a slow poll may still write into it."""
    if tier.source == "raw":
        return floor_to(now - grace, tier.width)
    if source_done is None:
        return None
    return floor_to(source_done, tier.width)


async def roll_tier(session_factory, tier: Tier, now: datetime, grace: timedelta,
                    gap: timedelta, source_done: datetime | None) -> tuple[int, datetime | None]:
    """Bring one tier up to date, a slice per transaction."""
    async with session_factory() as db:
        done = await get_done(db, tier)
        target = ready_until(tier, now, grace, source_done)
        if target is None:
            return 0, done
        if done is None:
            oldest = await oldest_source(db, tier)
            if oldest is None:
                return 0, None
            start = floor_to(oldest, tier.width)
        elif target <= done:
            return 0, done
        else:
            # Redo the last bucket: a late sample may have landed in it.
            start = done - tier.width
    total = 0
    while start < target:
        end = min(start + SLICE[tier.key], target)
        end = max(floor_to(end, tier.width), start + tier.width)
        async with session_factory() as db:
            total += await roll_range(db, tier, start, end, gap)
            await set_done(db, tier, end)
            await db.commit()
        start = end
    return total, target


async def run_pass(session_factory, now: datetime, grace: timedelta, gap: timedelta) -> PassResult:
    res = PassResult()
    source_done = None
    for tier in TIERS:
        rows, done = await roll_tier(session_factory, tier, now, grace, gap, source_done)
        res.rows[tier.key] = rows
        res.done_until[tier.key] = done
        source_done = done
    return res


# ── Rebuild ─────────────────────────────────────────────────────────────────

async def rebuild(session_factory, start: datetime, end: datetime, gap: timedelta) -> dict:
    """Re-summarise every tier over [start, end) from what its source still
    holds. Clamped to the source's oldest data at each step, so rebuilding a
    range older than raw retention re-derives the hourly and daily rows from
    the 5-minute ones instead of deleting them for want of raw samples."""
    out = {}
    for tier in TIERS:
        async with session_factory() as db:
            oldest = await oldest_source(db, tier)
            done = await get_done(db, tier)
        if oldest is None or done is None:
            out[tier.key] = 0
            continue
        lo = max(floor_to(start, tier.width), ceil_to(oldest, tier.width))
        hi = min(ceil_to(end, tier.width), done)
        written = 0
        while lo < hi:
            step = min(lo + SLICE[tier.key], hi)
            step = max(floor_to(step, tier.width), lo + tier.width)
            async with session_factory() as db:
                written += await roll_range(db, tier, lo, step, gap, replace=True)
                await db.commit()
            lo = step
        out[tier.key] = written
    return out


# ── Partitions of the raw table ─────────────────────────────────────────────

_BOUND = re.compile(r"FROM \((.+?)\) TO \((.+?)\)")


@dataclass(frozen=True)
class Partition:
    name: str
    lo: datetime | None     # None: MINVALUE
    hi: datetime | None     # None: MAXVALUE
    default: bool = False


def _parse_bound(value: str) -> datetime | None:
    value = value.strip().strip("'")
    if value.upper() in ("MINVALUE", "MAXVALUE"):
        return None
    return datetime.fromisoformat(value.replace(" ", "T"))


async def is_partitioned(db: AsyncSession) -> bool:
    return bool((await db.execute(text(
        "SELECT 1 FROM pg_partitioned_table WHERE partrelid = 'metrics'::regclass"))).scalar())


async def partitions(db: AsyncSession) -> list[Partition]:
    rows = (await db.execute(text("""
        SELECT c.relname, pg_get_expr(c.relpartbound, c.oid)
        FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
        WHERE i.inhparent = 'metrics'::regclass
    """))).all()
    out = []
    for name, bound in rows:
        if bound.strip().upper() == "DEFAULT":
            out.append(Partition(name, None, None, default=True))
            continue
        m = _BOUND.search(bound)
        if m:
            out.append(Partition(name, _parse_bound(m.group(1)), _parse_bound(m.group(2))))
    return out


def _covers(p: Partition, at: datetime) -> bool:
    return not p.default and (p.lo is None or p.lo <= at) and (p.hi is None or at < p.hi)


def _lit(at: datetime) -> str:
    return at.astimezone(IST).isoformat()


async def ensure_partitions(session_factory, now: datetime, days: int = PARTITION_DAYS_AHEAD) -> list[str]:
    """Create the daily partitions for today and the next `days` days (IST).

    Rows that already landed in the DEFAULT partition for a day are moved
    into that day's new partition in the same transaction -- Postgres refuses
    to create a partition while DEFAULT holds rows that belong to it.
    """
    created = []
    async with session_factory() as db:
        if not await is_partitioned(db):
            return created
        parts = await partitions(db)
    default = next((p.name for p in parts if p.default), None)
    day = ist_midnight(now)
    for _ in range(days + 1):
        if not any(_covers(p, day) for p in parts):
            name = "metrics_p" + day.astimezone(IST).strftime("%Y%m%d")
            nxt = day + timedelta(days=1)
            overlap = [p for p in parts if not p.default and (p.lo is None or p.lo < nxt)
                       and (p.hi is None or p.hi > day)]
            if overlap:
                log.error("Not creating %s: it would overlap %s", name, [p.name for p in overlap])
            else:
                async with session_factory() as db:
                    bounds = f"FROM ('{_lit(day)}') TO ('{_lit(nxt)}')"
                    if default:
                        await db.execute(text(f"CREATE TABLE {name} (LIKE metrics INCLUDING DEFAULTS)"))
                        await db.execute(text(
                            f"WITH moved AS (DELETE FROM {default} WHERE timestamp >= :a AND timestamp < :b "
                            f"RETURNING *) INSERT INTO {name} SELECT * FROM moved"), {"a": day, "b": nxt})
                        await db.execute(text(f"ALTER TABLE metrics ATTACH PARTITION {name} FOR VALUES {bounds}"))
                    else:
                        await db.execute(text(f"CREATE TABLE {name} PARTITION OF metrics FOR VALUES {bounds}"))
                    await db.commit()
                parts.append(Partition(name, day, nxt))
                created.append(name)
        day = day + timedelta(days=1)
    return created


# ── Retention ───────────────────────────────────────────────────────────────

async def _batched_delete(session_factory, table: str, pk: str, where: str, params: dict) -> int:
    total = 0
    for _ in range(RETENTION_MAX_BATCHES):
        async with session_factory() as db:
            result = await db.execute(text(f"""
                DELETE FROM {table} WHERE ({pk}) IN (
                    SELECT {pk} FROM {table} WHERE {where} LIMIT {RETENTION_BATCH})
            """), params)
            await db.commit()
        n = result.rowcount or 0
        total += n
        if n < RETENTION_BATCH:
            break
    return total


RAW_PK = "timestamp, device_id, metric_name, label_hash"
ROLLUP_PK = "bucket, device_id, metric_name, label_hash"


def raw_cutoff(now: datetime, done_5m: datetime | None) -> datetime | None:
    """Raw samples older than this may go. Never past what the 5-minute tier
    has summarised: if the worker falls behind, raw data is kept rather than
    lost before it has been rolled up."""
    if done_5m is None:
        return None
    return min(now - timedelta(days=raw_retention_days()), done_5m)


def partitions_to_drop(parts: list[Partition], cutoff: datetime) -> list[Partition]:
    """Day partitions whose every row is older than `cutoff`. Never DEFAULT,
    and never one whose upper bound is open."""
    return [p for p in parts if not p.default and p.hi is not None and p.hi <= cutoff]


async def apply_retention(session_factory, now: datetime) -> dict:
    out = {"dropped_partitions": [], "raw_rows": 0}
    async with session_factory() as db:
        done_5m = await get_done(db, TIER_5M)
        partitioned = await is_partitioned(db)
        parts = await partitions(db) if partitioned else []
    cutoff = raw_cutoff(now, done_5m)
    if cutoff is not None:
        if partitioned:
            for p in partitions_to_drop(parts, cutoff):
                async with session_factory() as db:
                    await db.execute(text(f"DROP TABLE {p.name}"))
                    await db.commit()
                out["dropped_partitions"].append(p.name)
            default = next((p.name for p in parts if p.default), None)
            if default:
                out["raw_rows"] = await _batched_delete(
                    session_factory, default, RAW_PK, "timestamp < :cut", {"cut": cutoff})
        else:
            out["raw_rows"] = await _batched_delete(
                session_factory, "metrics", RAW_PK, "timestamp < :cut", {"cut": cutoff})
    for tier in TIERS:
        cut = now - timedelta(days=tier.retention_days)
        out[tier.key] = await _batched_delete(
            session_factory, tier.table, ROLLUP_PK, "bucket < :cut", {"cut": cut})
    return out


# ── Status ──────────────────────────────────────────────────────────────────

async def publish_status(redis, payload: dict) -> None:
    if redis is None:
        return
    try:
        await redis.set(STATUS_KEY, json.dumps(payload, default=str))
    except Exception as e:  # status is a nicety; never fail a pass over it
        log.warning("Could not publish rollup status: %s", e)


__all__ = [
    "TIER_5M", "TIER_1H", "TIER_1D", "run_pass", "rebuild", "ensure_partitions",
    "apply_retention", "publish_status", "raw_cutoff", "ready_until", "roll_range",
]

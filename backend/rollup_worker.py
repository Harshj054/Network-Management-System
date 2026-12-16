#!/usr/bin/env python
"""Metric rollups, raw partitions and retention (RFP #23, #17).

    ./venv/bin/python rollup_worker.py --interval 60
    ./venv/bin/python rollup_worker.py --once

Every pass:
  1. summarises raw samples into 5-minute buckets, those into hourly ones,
     and those into IST days (app/metrics/rollup.py);
  2. runs any "rebuild this range" an admin queued from the UI;
  3. every RETENTION_EVERY seconds, creates the coming days' raw partitions
     and drops what is past retention -- raw by partition, tiers by row.

Singleton by `fcntl.flock`, like the poller and the compliance worker: two
workers would not corrupt anything (every write is an upsert), but they
would double the load for nothing.
"""
import argparse
import asyncio
import fcntl
import json
import logging
import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_ROOT))

import redis.asyncio as aioredis                         # noqa: E402

from app.collection.loaders import estate_slowest_interval  # noqa: E402
from app.core.config import settings                     # noqa: E402
from app.core.database import AsyncSessionLocal, engine  # noqa: E402
from app.core.metric_purge import purge_orphan_rollups   # noqa: E402
from app.metrics import rollup                           # noqa: E402
from app.metrics.tiers import retention_summary          # noqa: E402

LOCK_PATH = BACKEND_ROOT / "storage" / "rollup.lock"
RETENTION_EVERY = 600
# Counter rates: samples further apart than this straddle an outage. Same
# rule as the bandwidth chart (routes/metrics.py GAP_SECONDS/GAP_INTERVALS).
GAP_FLOOR = 600
GAP_INTERVALS = 2.5

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("nms.rollup.worker")

_stop = asyncio.Event()


def _acquire_lock():
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    handle = LOCK_PATH.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.error("Another rollup worker already holds %s — exiting", LOCK_PATH)
        sys.exit(1)
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


async def timing() -> tuple[timedelta, timedelta]:
    """(grace, gap) from the polling policies in force: a bucket is only
    summarised once the slowest poll that could still write into it is due,
    and counter samples that far apart are not differenced."""
    async with AsyncSessionLocal() as db:
        slowest = await estate_slowest_interval(db, ("system", "interfaces", "storage"))
        slowest_if = await estate_slowest_interval(db, ("interfaces",))
    grace = min(max(rollup.MIN_GRACE, timedelta(seconds=2 * slowest)), rollup.MAX_GRACE)
    gap = timedelta(seconds=max(GAP_FLOOR, GAP_INTERVALS * slowest_if))
    return grace, gap


async def _drain_rebuilds(redis, gap) -> None:
    if redis is None:
        return
    while True:
        raw = await redis.lpop(rollup.REBUILD_QUEUE)
        if raw is None:
            return
        job = json.loads(raw)
        start = datetime.fromisoformat(job["start"])
        end = datetime.fromisoformat(job["end"])
        log.info("Rebuilding rollups %s → %s (requested by %s)", start, end, job.get("requested_by"))
        t0 = time.monotonic()
        status = {**job, "started_at": datetime.now(timezone.utc).isoformat()}
        try:
            status["rows"] = await rollup.rebuild(AsyncSessionLocal, start, end, gap)
            status["state"] = "done"
        except Exception as e:
            log.exception("Rebuild failed")
            status.update(state="failed", error=str(e)[:300])
        status["finished_at"] = datetime.now(timezone.utc).isoformat()
        status["seconds"] = round(time.monotonic() - t0, 1)
        await redis.set(rollup.REBUILD_LAST_KEY, json.dumps(status))


async def run_once(redis, state: dict) -> None:
    now = datetime.now(timezone.utc)
    grace, gap = await timing()
    t0 = time.monotonic()
    error = None
    res = None
    try:
        res = await rollup.run_pass(AsyncSessionLocal, now, grace, gap)
        if any(res.rows.values()):
            log.info("Rolled up %s", ", ".join(f"{k}: {v} rows" for k, v in res.rows.items()))
    except Exception as e:
        log.exception("Rollup pass failed")
        error = str(e)[:300]

    try:
        await _drain_rebuilds(redis, gap)
    except Exception:
        log.exception("Rebuild queue failed")

    if time.monotonic() - state.get("last_retention", 0) >= RETENTION_EVERY:
        state["last_retention"] = time.monotonic()
        try:
            created = await rollup.ensure_partitions(AsyncSessionLocal, now)
            if created:
                log.info("Created partitions %s", ", ".join(created))
            kept = await rollup.apply_retention(AsyncSessionLocal, now)
            orphans = await purge_orphan_rollups(max_batches=rollup.RETENTION_MAX_BATCHES)
            state["retention"] = {**kept, "orphan_rows": orphans,
                                  "at": datetime.now(timezone.utc).isoformat()}
            if kept["dropped_partitions"] or kept["raw_rows"] or any(
                    kept[k] for k in ("5m", "1h", "1d")) or orphans:
                log.info("Retention: %s", state["retention"])
        except Exception as e:
            log.exception("Retention/partition upkeep failed")
            error = error or str(e)[:300]

    await rollup.publish_status(redis, {
        "at": now.isoformat(),
        "seconds": round(time.monotonic() - t0, 2),
        "grace_seconds": int(grace.total_seconds()),
        "gap_seconds": int(gap.total_seconds()),
        "done_until": {k: (v.isoformat() if v else None) for k, v in (res.done_until if res else {}).items()},
        "rows": res.rows if res else {},
        "retention_days": retention_summary(),
        "last_retention": state.get("retention"),
        "error": error,
    })


async def main(args) -> int:
    lock = _acquire_lock()
    redis = aioredis.from_url(settings.REDIS_URL)
    try:
        await redis.ping()
    except Exception as e:
        log.warning("Redis unavailable (%s); running without status or rebuilds", e)
        redis = None
    state: dict = {}
    try:
        if args.once:
            await run_once(redis, state)
            return 0
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, _stop.set)
        log.info("Rollup worker starting (interval=%ss, retention=%s)", args.interval, retention_summary())
        while not _stop.is_set():
            await run_once(redis, state)
            try:
                await asyncio.wait_for(_stop.wait(), timeout=args.interval)
            except asyncio.TimeoutError:
                pass
        log.info("Rollup worker stopped")
        return 0
    finally:
        lock.close()
        if redis is not None:
            await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", type=int, default=60, help="seconds between passes (default 60)")
    parser.add_argument("--once", action="store_true", help="run one pass and exit")
    sys.exit(asyncio.run(main(parser.parse_args())))

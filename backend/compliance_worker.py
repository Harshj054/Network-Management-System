#!/usr/bin/env python
"""Scheduled compliance evaluation.

    ./venv/bin/python compliance_worker.py --interval 3600
    ./venv/bin/python compliance_worker.py --once

Takes an `fcntl.flock` singleton, the same discipline poller_worker.py uses.
Two concurrent runs would not corrupt anything — the tables are ordinary —
but they would write two runs seconds apart with near-identical findings,
and the trend chart would show a sawtooth that reflects the scheduler
rather than the estate. The poller's two-owner problem is a known hazard in
this codebase and is not worth reproducing.
"""
import argparse
import asyncio
import fcntl
import logging
import os
import signal
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_ROOT))

from app import audit                                  # noqa: E402
from app.compliance.runner import run_compliance       # noqa: E402
from app.core.database import AsyncSessionLocal, engine  # noqa: E402

LOCK_PATH = BACKEND_ROOT / "storage" / "compliance.lock"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("nms.compliance.worker")

_stop = asyncio.Event()


def _acquire_lock():
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    handle = LOCK_PATH.open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.error(
            "Another compliance worker already holds %s — exiting", LOCK_PATH
        )
        sys.exit(1)
    handle.write(str(os.getpid()))
    handle.flush()
    return handle            # kept open for the process lifetime


async def _run_once(trigger: str) -> int:
    async with AsyncSessionLocal() as db:
        run = await run_compliance(db, trigger=trigger,
                                   actor_name=audit.system_actor().name)
        log.info(
            "run %s: %s checks failing, %s warning, %s passing "
            "(%s findings over %s devices, version %s)",
            run.id, run.checks_failing, run.checks_warning, run.checks_passing,
            run.count_fail + run.count_warn + run.count_error,
            run.devices_evaluated, run.checks_version,
        )
        return run.checks_failing


# SLA standings and link SLAs (Tasks 3.2, 3.3) run here too, on their own
# shorter timer: they share this worker's loop pattern and its singleton
# lock, and neither needs anything the poller holds.
SLA_INTERVAL_SECONDS = int(os.environ.get("SLA_INTERVAL_SECONDS", "300"))


async def _sla_loop() -> None:
    import redis.asyncio as aioredis
    from app.core.config import settings
    from app.sla import links, service
    redis = aioredis.from_url(settings.REDIS_URL)
    log.info("SLA evaluator starting (interval=%ss)", SLA_INTERVAL_SECONDS)
    try:
        while not _stop.is_set():
            try:
                stats = await service.evaluate_all(redis=redis)
                link_stats = await links.evaluate_sla(redis=redis)
                log.info("SLA run: %s SLA(s), %s standings, %s raised, %s cleared; "
                         "%s link group(s), %s raised, %s cleared",
                         stats["slas"], stats["standings"], stats["raised"], stats["cleared"],
                         link_stats["groups"], link_stats["raised"], link_stats["cleared"])
            except Exception:
                log.exception("SLA run failed, continuing")
            try:
                await asyncio.wait_for(_stop.wait(), timeout=SLA_INTERVAL_SECONDS)
            except asyncio.TimeoutError:
                pass
    finally:
        await redis.aclose()


RULES_TICK_SECONDS = int(os.environ.get("RULES_TICK_SECONDS", "30"))
WORKFLOW_TICK_SECONDS = int(os.environ.get("WORKFLOW_TICK_SECONDS", "15"))


async def _tick_loop(name: str, every: int, fn) -> None:
    """Run `fn(redis)` every `every` seconds until stopped; never dies."""
    import redis.asyncio as aioredis
    from app.core.config import settings
    redis = aioredis.from_url(settings.REDIS_URL)
    log.info("%s starting (tick=%ss)", name, every)
    try:
        while not _stop.is_set():
            try:
                await fn(redis)
            except Exception:
                log.exception("%s failed, continuing", name)
            try:
                await asyncio.wait_for(_stop.wait(), timeout=every)
            except asyncio.TimeoutError:
                pass
    finally:
        await redis.aclose()


async def _rules_tick(redis) -> None:
    """Rule engine (Task 4.1) and sigma thresholds (Task 4.2): each rule or
    profile runs on its own frequency; this only checks who is due."""
    from app.alarms import baseline
    from app.rules import engine as rules
    r = await rules.run_due(redis=redis)
    if r["rules"] or r["failed"]:
        log.info("rules: %s run, %s raised, %s cleared, %s failed",
                 r["rules"], r["raised"], r["cleared"], r["failed"])
    b = await baseline.run_due(redis=redis)
    if b["profiles"] or b["failed"]:
        log.info("sigma: %s profile(s), %s raised, %s cleared, %s failed",
                 b["profiles"], b["raised"], b["cleared"], b["failed"])


REPORT_TICK_SECONDS = int(os.environ.get("REPORT_SCHEDULE_TICK_SECONDS", "60"))


async def _reports_tick(redis) -> None:
    """Scheduled reports (Task 9.2): run whichever schedules are due."""
    from app.reports import schedule
    r = await schedule.run_due()
    if r["due"]:
        log.info("report schedules: %s due, %s ran, %s failed", r["due"], r["ran"], r["failed"])


async def _workflow_tick(redis) -> None:
    from app.alarms import workflow
    s = await workflow.sweep(redis=redis)
    if any(s.values()):
        log.info("workflow: %s", s)


async def _workflow_listen() -> None:
    import redis.asyncio as aioredis
    from app.alarms import workflow
    from app.core.config import settings
    redis = aioredis.from_url(settings.REDIS_URL)
    try:
        while not _stop.is_set():
            try:
                await workflow.listen(settings.REDIS_URL, _stop, redis=redis)
            except Exception:
                log.exception("workflow listener dropped; retrying in 5 s")
                try:
                    await asyncio.wait_for(_stop.wait(), timeout=5)
                except asyncio.TimeoutError:
                    pass
    finally:
        await redis.aclose()


async def main(args) -> int:
    lock = _acquire_lock()
    try:
        if args.once:
            return await _run_once("manual")

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, _stop.set)

        log.info("Compliance worker starting (interval=%ss)", args.interval)
        sla_task = asyncio.create_task(_sla_loop())
        side_tasks = [
            asyncio.create_task(_tick_loop("rule engine", RULES_TICK_SECONDS, _rules_tick)),
            asyncio.create_task(_tick_loop("alarm workflow", WORKFLOW_TICK_SECONDS,
                                           _workflow_tick)),
            asyncio.create_task(_workflow_listen()),
            asyncio.create_task(_tick_loop("report schedules", REPORT_TICK_SECONDS,
                                           _reports_tick)),
        ]
        while not _stop.is_set():
            try:
                await _run_once("scheduled")
            except Exception:
                # A failed run must not stop the schedule: the next one may
                # well succeed, and a worker that exits on the first error
                # silently stops producing evidence.
                log.exception("compliance run failed, continuing")
            try:
                await asyncio.wait_for(_stop.wait(), timeout=args.interval)
            except asyncio.TimeoutError:
                pass
        await sla_task
        await asyncio.gather(*side_tasks, return_exceptions=True)
        log.info("Compliance worker stopped")
        return 0
    finally:
        lock.close()
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", type=int, default=3600,
                        help="seconds between runs (default 3600)")
    parser.add_argument("--once", action="store_true",
                        help="run a single evaluation and exit")
    opts = parser.parse_args()
    sys.exit(asyncio.run(main(opts)) if opts.once else asyncio.run(main(opts)) or 0)

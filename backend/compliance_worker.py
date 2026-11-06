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


async def main(args) -> int:
    lock = _acquire_lock()
    try:
        if args.once:
            return await _run_once("manual")

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, _stop.set)

        log.info("Compliance worker starting (interval=%ss)", args.interval)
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

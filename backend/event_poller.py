#!/usr/bin/env python
"""Third-party event API poller (Task 4.3).

    ./venv/bin/python event_poller.py            # loop
    ./venv/bin/python event_poller.py --once

Polls every enabled `poll` event source when it is due, and once a day
deletes events older than EVENT_RETENTION_DAYS (default 90).
"""
import argparse
import asyncio
import fcntl
import logging
import os
import signal
import sys
import time
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_ROOT))

from app.core.database import AsyncSessionLocal, engine  # noqa: E402

LOCK_PATH = BACKEND_ROOT / "storage" / "event_poller.lock"
TICK_S = 15
RETENTION_DAYS = int(os.environ.get("EVENT_RETENTION_DAYS", "90"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("nms.events.worker")
_stop = asyncio.Event()


def _acquire_lock():
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    f = open(LOCK_PATH, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.error("another event poller holds %s; exiting", LOCK_PATH)
        sys.exit(1)
    return f


async def main(once: bool) -> int:
    import redis.asyncio as aioredis
    from app.core.config import settings
    from app.events import ingest, poller
    lock = _acquire_lock()
    redis = aioredis.from_url(settings.REDIS_URL)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, _stop.set)
    log.info("Event poller starting (tick=%ss, retention=%sd)", TICK_S, RETENTION_DAYS)
    last_purge = 0.0
    try:
        while not _stop.is_set():
            try:
                stats = await poller.run_due(redis=redis)
                if stats["polled"]:
                    log.info("event poll: %s source(s), %s failed", stats["polled"],
                             stats["failed"])
                if time.monotonic() - last_purge > 86400:
                    async with AsyncSessionLocal() as s:
                        n = await ingest.purge(s, RETENTION_DAYS)
                        await s.commit()
                    if n:
                        log.info("event retention: deleted %s event(s)", n)
                    last_purge = time.monotonic()
            except Exception:
                log.exception("event poll failed, continuing")
            if once:
                break
            try:
                await asyncio.wait_for(_stop.wait(), timeout=TICK_S)
            except asyncio.TimeoutError:
                pass
    finally:
        await redis.aclose()
        lock.close()
        await engine.dispose()
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--once", action="store_true")
    sys.exit(asyncio.run(main(p.parse_args().once)))

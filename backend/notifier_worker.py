#!/usr/bin/env python
"""Notification dispatcher worker (Task 5.1).

    ./venv/bin/python notifier_worker.py            # loop
    ./venv/bin/python notifier_worker.py --once     # one sweep

Listens on K4 (`nms_realtime`) and dispatches the moment an alarm changes;
sweeps every NOTIFY_TICK_SECONDS (default 20) for anything missed, due
escalation steps and retries; once a day deletes delivery-log rows older than
NOTIFY_LOG_RETENTION_DAYS (default 90) and acknowledged pop-ups older than 30
days. No email or SMS is sent: those channel kinds are reserved slots.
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

LOCK_PATH = BACKEND_ROOT / "storage" / "notifier.lock"
TICK_S = int(os.environ.get("NOTIFY_TICK_SECONDS", "20"))
RETENTION_DAYS = int(os.environ.get("NOTIFY_LOG_RETENTION_DAYS", "90"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("nms.notify.worker")
_stop = asyncio.Event()


def _acquire_lock():
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    f = open(LOCK_PATH, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.error("another notifier holds %s; exiting", LOCK_PATH)
        sys.exit(1)
    return f


async def main(once: bool) -> int:
    import redis.asyncio as aioredis
    from app.core.config import settings
    from app.notify import dispatcher
    from app.notify.channels import script_dir
    lock = _acquire_lock()
    redis = aioredis.from_url(settings.REDIS_URL)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, _stop.set)
    script_dir().mkdir(parents=True, exist_ok=True)
    log.info("Notifier starting (tick=%ss, log retention=%sd, scripts in %s)",
             TICK_S, RETENTION_DAYS, script_dir())
    listener = None if once else asyncio.create_task(
        dispatcher.listen(settings.REDIS_URL, _stop, redis=redis))
    last_purge = 0.0
    try:
        while not _stop.is_set():
            try:
                stats = await dispatcher.sweep(redis=redis)
                if stats["claimed"] or stats["retried"]:
                    log.info("notify sweep: %s", stats)
                if time.monotonic() - last_purge > 86400:
                    async with AsyncSessionLocal() as s:
                        n = await dispatcher.purge(s, RETENTION_DAYS)
                        await s.commit()
                    if n:
                        log.info("notify retention: deleted %s row(s)", n)
                    last_purge = time.monotonic()
            except Exception:
                log.exception("notify sweep failed, continuing")
            if once:
                break
            try:
                await asyncio.wait_for(_stop.wait(), timeout=TICK_S)
            except asyncio.TimeoutError:
                pass
    finally:
        _stop.set()
        if listener is not None:
            await asyncio.gather(listener, return_exceptions=True)
        await redis.aclose()
        lock.close()
        await engine.dispose()
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--once", action="store_true")
    sys.exit(asyncio.run(main(p.parse_args().once)))

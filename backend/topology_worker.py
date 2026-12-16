#!/usr/bin/env python
"""Scheduled topology discovery (Task 6.2, RFP #29).

    ./venv/bin/python topology_worker.py            # loop
    ./venv/bin/python topology_worker.py --once     # one pass now, then exit

Every TOPOLOGY_TICK_SECONDS (default 60) it reads topology_settings; when the
schedule is enabled and interval_minutes have passed since the last pass, it
runs topology_discovery.run_topology_discovery(). The run itself holds a
Postgres advisory lock, so a "Run now" from the UI and this worker never
overlap. The schedule is off until an administrator turns it on.

The same tick polls hypervisor connections that are due (Task 8.3,
app.virt.service.run_due); each connection has its own interval.
"""
import argparse
import asyncio
import fcntl
import logging
import os
import signal
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_ROOT))

from app.core.database import AsyncSessionLocal, engine  # noqa: E402

LOCK_PATH = BACKEND_ROOT / "storage" / "topology.lock"
TICK_S = int(os.environ.get("TOPOLOGY_TICK_SECONDS", "60"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("nms.topology.worker")
_stop = asyncio.Event()


def _acquire_lock():
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    f = open(LOCK_PATH, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.error("another topology worker holds %s; exiting", LOCK_PATH)
        sys.exit(1)
    return f


async def due() -> bool:
    from topology_discovery import get_settings
    async with AsyncSessionLocal() as s:
        st = await get_settings(s)
        await s.commit()
        if not st.enabled:
            return False
        if st.last_run_at is None:
            return True
        return datetime.now(timezone.utc) - st.last_run_at >= timedelta(minutes=st.interval_minutes)


async def main(once: bool) -> int:
    from app import audit
    from topology_discovery import run_topology_discovery
    lock = _acquire_lock()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, _stop.set)
    log.info("Topology worker starting (tick=%ss)", TICK_S)
    try:
        while not _stop.is_set():
            try:
                if once or await due():
                    result = await run_topology_discovery()
                    log.info("topology pass: %s", result)
                    if result.get("status") == "ok":
                        await audit.record_standalone(
                            "topology.discover.scheduled", object_type="topology",
                            object_id="schedule", object_label="Scheduled topology discovery",
                            detail={k: result.get(k) for k in (
                                "devices_scanned", "links", "created", "aged_out",
                                "by_protocol", "subnets", "fdb_entries", "seconds")})
            except Exception:
                log.exception("topology pass failed, continuing")
            # Hypervisor connections (Task 8.3) share this worker's tick;
            # each connection keeps its own interval.
            try:
                from app.virt.service import run_due as virt_run_due
                v = await virt_run_due()
                if v.get("polled"):
                    log.info("virtualisation: %s", v)
            except Exception:
                log.exception("virtualisation polling failed, continuing")
            if once:
                break
            try:
                await asyncio.wait_for(_stop.wait(), TICK_S)
            except asyncio.TimeoutError:
                pass
    finally:
        await engine.dispose()
        lock.close()
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true")
    sys.exit(asyncio.run(main(p.parse_args().once)))

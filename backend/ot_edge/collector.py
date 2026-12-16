"""The OT edge process: K2 collectors in, one-way messages out.

The scheduler is the central poller's own (app.collection.scheduler), fed
from the signed bundle instead of the database, so OT devices are polled by
exactly the code -- and the polling policies and profiles -- that IT devices
are. Only where results go differs: instead of the database they become
messages on the diode. Up/down is decided here, where every ping is seen,
and travels with the result; the central side applies it as-is.

Maintenance suppression is not applied at the edge: the bundle is a
snapshot carried by hand and a maintenance window opened later on the
central side cannot reach it. The central side still ignores nothing it is
sent; suppression of alarms there is unaffected.
"""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
import time
from dataclasses import replace
from datetime import datetime, timezone

from ot_edge import frame
from ot_edge.sender import make_sender

log = logging.getLogger("ot_edge")

HELLO_SECONDS = 30
SYSLOG_FLUSH_SECONDS = 1.0
ITEMS_PER_MESSAGE = 200
SYSLOG_PER_MESSAGE = 500


def _now() -> datetime:
    return datetime.now(timezone.utc)


def env_defaults(payload: dict | None = None) -> None:
    """The shared code reads central settings at import; the edge has none.

    SECRET_KEY / FERNET_KEY are never used on the edge (no logins, nothing
    stored encrypted) but must exist for app.core.config to import. The
    polling default must match the central side's so unconfigured
    components keep their usual interval.
    """
    from cryptography.fernet import Fernet
    os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(32))
    os.environ.setdefault("FERNET_KEY", Fernet.generate_key().decode())
    if payload and (payload.get("targets") or {}).get("poll_interval_seconds"):
        os.environ["POLL_INTERVAL_SECONDS"] = str(payload["targets"]["poll_interval_seconds"])


class OtEdge:
    def __init__(self, payload: dict, *, sender=None, epoch: bytes | None = None):
        import base64
        self.payload = payload
        self.node = payload["node"]
        self.key = base64.b64decode(payload["key"])
        self.encoder = frame.Encoder(self.node, self.key, k=payload.get("fec_k") or frame.DEFAULT_K,
                                     epoch=epoch)
        self.sender = sender or make_sender(payload.get("transport") or {})
        self.started_at = _now()
        self.started_mono = time.monotonic()
        # The edge's own claim of when it was watching. Shown centrally for
        # comparison only: the receiver derives observation from what arrives.
        self.run_key = f"edge:{self.encoder.epoch.hex()}"
        devices = (payload.get("targets") or {}).get("devices") or []
        self.ip_to_device = {d["ip"]: d["id"] for d in devices}
        self.messages = 0
        self.items_sent = 0
        self.syslog_forwarded = 0
        self.syslog_unknown = 0
        self._syslog: list[dict] = []
        self.scheduler = None
        self._lock = asyncio.Lock()

    # ── sending ──

    async def send(self, msg: dict) -> None:
        # One message at a time, so seq order on the wire is message order.
        async with self._lock:
            frames = self.encoder.frames(msg)
            await self.sender.send(frames)
            self.messages += 1

    async def send_items(self, items: list[dict], syslog: list[dict] = ()) -> None:
        syslog = list(syslog)
        while items or syslog:
            chunk, items = items[:ITEMS_PER_MESSAGE], items[ITEMS_PER_MESSAGE:]
            logs, syslog = syslog[:SYSLOG_PER_MESSAGE], syslog[SYSLOG_PER_MESSAGE:]
            await self.send({"t": "data", "at": _now().isoformat(), "items": chunk, "syslog": logs})
            self.items_sent += len(chunk)

    def stats(self) -> dict:
        sched = self.scheduler
        return {
            "bundle_serial": self.payload.get("serial"),
            "devices": len(sched.devices) if sched else len(self.ip_to_device),
            "jobs": len(sched.jobs) if sched else 0,
            "messages": self.messages,
            "items_sent": self.items_sent,
            "frames_sent": getattr(self.sender, "sent", 0),
            "send_errors": getattr(self.sender, "errors", 0),
            "seq": self.encoder.seq,
            "syslog_forwarded": self.syslog_forwarded,
            "syslog_unknown_source": self.syslog_unknown,
            "uptime_seconds": round(time.monotonic() - self.started_mono),
        }

    async def hello(self) -> None:
        now = _now()
        await self.send({"t": "hello", "at": now.isoformat(), "stats": self.stats(),
                         "run": {"run_key": self.run_key, "started_at": self.started_at.isoformat(),
                                 "last_seen_at": now.isoformat()}})

    # ── syslog from OT devices ──

    def syslog_received(self, data: bytes, source_ip: str) -> None:
        dev_id = self.ip_to_device.get(source_ip)
        if dev_id is None:
            # The central side cannot register devices from across a diode.
            self.syslog_unknown += 1
            return
        parsed = parse_syslog(data, source_ip)
        if not parsed:
            return
        self._syslog.append({"device_id": dev_id, "at": _now().isoformat(),
                             "facility": parsed.get("facility"), "severity": parsed.get("severity"),
                             "severity_num": parsed.get("severity_num"),
                             "message": parsed.get("message"), "app_name": parsed.get("app_name"),
                             "msgid": parsed.get("msgid")})

    async def flush_syslog(self) -> None:
        if self._syslog:
            batch, self._syslog = self._syslog, []
            await self.send_items([], batch)
            self.syslog_forwarded += len(batch)

    # ── running ──

    def build_scheduler(self):
        import app.collection.core  # noqa: F401  registers the collectors
        from app.pollers.snapshot import from_config
        snap = from_config(self.payload["targets"])
        self.scheduler = scheduler_class()(self, snap)
        return self.scheduler

    async def run(self) -> None:
        sched = self.build_scheduler()

        async def every(seconds, fn):
            while True:
                try:
                    await fn()
                except Exception as e:
                    log.warning(f"{getattr(fn, '__name__', fn)} failed: {e!r}")
                await asyncio.sleep(seconds)

        tasks = [asyncio.create_task(every(HELLO_SECONDS, self.hello)),
                 asyncio.create_task(every(SYSLOG_FLUSH_SECONDS, self.flush_syslog))]
        port = self.payload.get("syslog_port") or os.environ.get("OT_EDGE_SYSLOG_PORT")
        if port:
            loop = asyncio.get_running_loop()
            await loop.create_datagram_endpoint(lambda: _SyslogProtocol(self),
                                                local_addr=("0.0.0.0", int(port)))
            log.info(f"Forwarding syslog received on UDP {port}")
        log.info(f"OT edge {self.node}: {len(self.ip_to_device)} device(s), one-way via "
                 f"{(self.payload.get('transport') or {}).get('mode')}")
        try:
            await sched.run()
        finally:
            for t in tasks:
                t.cancel()


class _SyslogProtocol(asyncio.DatagramProtocol):
    def __init__(self, edge: OtEdge):
        self.edge = edge

    def datagram_received(self, data, addr):
        try:
            self.edge.syslog_received(data, addr[0])
        except Exception as e:
            log.debug(f"syslog from {addr[0]} dropped: {e!r}")


def parse_syslog(data: bytes, source_ip: str) -> dict | None:
    try:
        from syslog_receiver import parse_syslog as central_parse
    except Exception:
        central_parse = None
    if central_parse is not None:
        return central_parse(data, source_ip)
    text = data.decode("utf-8", errors="replace").strip()
    pri, sev = 14, 6
    if text.startswith("<") and ">" in text[:5]:
        try:
            pri = int(text[1:text.index(">")])
            text = text[text.index(">") + 1:]
            sev = pri & 7
        except ValueError:
            pass
    names = ["emerg", "alert", "crit", "err", "warning", "notice", "info", "debug"]
    return {"facility": pri >> 3, "severity_num": sev, "severity": names[sev], "message": text,
            "app_name": None, "msgid": None}


_SCHEDULER_CLASS = None


def scheduler_class():
    """Built on first use, so importing ot_edge never pulls in the scheduler."""
    global _SCHEDULER_CLASS
    if _SCHEDULER_CLASS is not None:
        return _SCHEDULER_CLASS
    from app.collection.contract import AVAILABILITY, SYSTEM
    from app.collection.scheduler import RECHECK_SECONDS, Scheduler
    from app.pollers.ingest import encode_item

    class OtScheduler(Scheduler):
        def __init__(self, edge: OtEdge, snapshot):
            async def loader():
                return snapshot
            super().__init__(None, loader=loader)
            self.edge = edge

        async def _refresh_suppressed(self) -> None:
            return None

        async def process_batch(self, batch: list) -> None:
            items = []
            for job, at, result in batch:
                dev_id, component = job.spec.device_id, job.spec.component
                dev = self.devices.get(dev_id)
                status = None
                if component == AVAILABILITY and dev is not None:
                    status = self.decide_status(dev_id, dev.status, result, at)
                    if not result.reachable and status != "down":
                        self.bring_forward(job, self.mono() + min(job.spec.interval, RECHECK_SECONDS))
                    self.devices[dev_id] = replace(dev, status=status)
                elif component == SYSTEM and dev is not None:
                    if result.snmp_ok:
                        rt = self.runtime[dev_id]
                        rt.fail_count, rt.first_fail_at = 0, None
                    self.devices[dev_id] = replace(
                        dev, snmp_status="on" if result.snmp_ok else "off")
                try:
                    job_doc = self.job_status(job)
                except Exception:
                    job_doc = None
                items.append(encode_item(dev_id, component, job.spec.interval, at, result,
                                         status if status in ("up", "down") else None, job_doc))
            if items:
                await self.edge.send_items(items)

    _SCHEDULER_CLASS = OtScheduler
    return OtScheduler

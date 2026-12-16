"""Reaching a device from the NMS server: ping, traceroute, and web UI sessions.

Ping and traceroute stream the raw output.

The point is the full report, not a yes/no: the response body is the tool's
own output, line by line as it is produced, so the browser can show it the way
a terminal would. The last line is a marker carrying the exit code:

    \x1eEXIT <code>

(\x1e, the ASCII record separator, cannot appear in the tools' output.)

Safety:
* the target is the device's stored IP address, never text from the request,
  and the command is run without a shell, so nothing can be injected;
* runs are capped in count, packets, hops and time;
* a run is killed as soon as the browser disconnects (the dialog closed).
"""
import asyncio
import ipaddress
import json
import logging
import re
import statistics
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Literal
import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import get_current_user
from app.core import webui_sessions
from app.core.access import ensure_device_access
from app.core.config import settings
from app.core.database import get_db
from app.models.device import Device
from app.models.user import User

log = logging.getLogger(__name__)

router = APIRouter(prefix="/devices", tags=["diagnostics"])

# Across all users. Each run is one small process; this only stops a burst of
# clicks from piling up dozens of them.
MAX_CONCURRENT_RUNS = 10
_runs = asyncio.Semaphore(MAX_CONCURRENT_RUNS)

EXIT_MARKER = "\x1eEXIT"

TOOLS = {
    # 4 echo requests, 1 s apart, waiting up to 2 s for each reply.
    "ping": {
        "argv": lambda ip: ["ping", "-c", "4", "-W", "2", ip],
        "timeout": 30,
        "audit": "device.ping",
    },
    # ICMP echo probes (-I), as Windows tracert sends: the default UDP probes
    # are dropped by most firewalls, which turned every hop past the first
    # into "* * *". Numeric (no reverse DNS: on a network without it every
    # hop would stall), 3 probes per hop, 2 s wait, at most 30 hops.
    "traceroute": {
        "argv": lambda ip: ["traceroute", "-I", "-n", "-q", "3", "-w", "2", "-m", "30", ip],
        "timeout": 150,
        "audit": "device.traceroute",
    },
}


async def _stream(argv: list[str], timeout: int):
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
    )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    timed_out = False
    try:
        yield f"$ {' '.join(argv)}\n\n"
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                timed_out = True
                break
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), remaining)
            except asyncio.TimeoutError:
                timed_out = True
                break
            if not line:
                break
            yield line.decode("utf-8", errors="replace")
        if timed_out:
            proc.kill()
            yield f"\nStopped after {timeout} seconds.\n"
        code = await proc.wait()
        yield f"{EXIT_MARKER} {code}\n"
    finally:
        # Reached on normal completion and also when the client disconnects
        # (the generator is closed): never leave the process running.
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def _device_ip(db: AsyncSession, user: User, device_id: int) -> tuple[Device, str]:
    await ensure_device_access(db, user, device_id)
    device = (await db.execute(select(Device).where(Device.id == device_id))).scalar_one_or_none()
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
    try:
        # Validated even though it comes from the database: it becomes a
        # command argument or a URL host, and must be nothing but an address.
        return device, str(ipaddress.ip_address(device.ip_address.strip()))
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The device has no valid IP address")


# ── Continuous reachability monitor (Task 5.2, RFP #26) ──────────────────
#
# One ping per interval for up to an hour, streamed as NDJSON: a line per
# probe {"seq", "at", "rtt_ms"} (rtt_ms null = lost), and a closing
# {"done": true, ...summary}. Jitter is the mean absolute difference between
# consecutive answered probes (RFC 3550 style, unsmoothed). The browser keeps
# the samples and exports them as CSV; closing the dialog kills the ping.

MAX_MONITORS = 10
_monitors = asyncio.Semaphore(MAX_MONITORS)
MONITOR_MAX_SECONDS = 3600
_REPLY = re.compile(r"^\[(?P<ts>[\d.]+)\].*icmp_seq=(?P<seq>\d+).*time=(?P<rtt>[\d.]+) ms")
_NO_ANSWER = re.compile(r"^\[(?P<ts>[\d.]+)\] no answer yet for icmp_seq=(?P<seq>\d+)")
_TRANSMITTED = re.compile(r"^(?P<n>\d+) packets transmitted")


def parse_ping_line(line: str) -> dict | None:
    """A probe result from `ping -D -O` output, or None for any other line."""
    m = _REPLY.match(line)
    if m:
        return {"seq": int(m["seq"]), "at": _ts(m["ts"]), "rtt_ms": float(m["rtt"])}
    m = _NO_ANSWER.match(line)
    if m:
        return {"seq": int(m["seq"]), "at": _ts(m["ts"]), "rtt_ms": None}
    return None


def _ts(epoch: str) -> str:
    return datetime.fromtimestamp(float(epoch), timezone.utc).isoformat()


class ReachStats:
    def __init__(self):
        self.results: dict[int, float | None] = {}
        self.transmitted = 0

    def add(self, sample: dict) -> None:
        # A late reply replaces an earlier "no answer yet" for the same probe.
        if sample["rtt_ms"] is not None or sample["seq"] not in self.results:
            self.results[sample["seq"]] = sample["rtt_ms"]

    def summary(self) -> dict:
        sent = max(self.transmitted, max(self.results, default=0))
        rtts = [self.results[k] for k in sorted(self.results) if self.results[k] is not None]
        received = len(rtts)
        diffs = [abs(b - a) for a, b in zip(rtts, rtts[1:])]
        r = lambda v: round(v, 3) if v is not None else None  # noqa: E731
        return {
            "sent": sent, "received": received,
            "loss_pct": round(100.0 * (sent - received) / sent, 2) if sent else None,
            "rtt_min_ms": r(min(rtts)) if rtts else None,
            "rtt_avg_ms": r(statistics.fmean(rtts)) if rtts else None,
            "rtt_max_ms": r(max(rtts)) if rtts else None,
            "jitter_ms": r(statistics.fmean(diffs)) if diffs else None,
        }


async def _monitor(argv: list[str], seconds: int):
    proc = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL)
    stats = ReachStats()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds + 10
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), remaining)
            except asyncio.TimeoutError:
                break
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            sample = parse_ping_line(line)
            if sample is not None:
                stats.add(sample)
                yield json.dumps(sample) + "\n"
                continue
            m = _TRANSMITTED.match(line)
            if m:
                stats.transmitted = int(m["n"])
        try:
            # ping exits by itself at -w; only an overrun is killed.
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
        yield json.dumps({"done": True, **stats.summary()}) + "\n"
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


@router.get("/{device_id}/diagnostics/monitor")
async def reachability_monitor(
    device_id: int,
    interval: float = Query(1.0, ge=0.5, le=60),
    seconds: int = Query(300, ge=5, le=MONITOR_MAX_SECONDS),
    timeout: int = Query(2, ge=1, le=10),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    device, ip = await _device_ip(db, user, device_id)
    if _monitors.locked():
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            detail="Too many reachability monitors are running. Try again later.")
    await audit.record(
        db, "device.monitor",
        object_type="device", object_id=str(device.id), object_label=ip,
        detail={"ip_address": ip, "interval": interval, "seconds": seconds},
    )
    await db.commit()
    argv = ["ping", "-n", "-D", "-O", "-i", f"{interval:g}", "-W", str(timeout),
            "-w", str(seconds), ip]

    async def body():
        async with _monitors:
            async for chunk in _monitor(argv, seconds):
                yield chunk

    return StreamingResponse(body(), media_type="application/x-ndjson",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


@router.get("/{device_id}/diagnostics/{tool}")
async def run_diagnostic(
    device_id: int,
    tool: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    spec = TOOLS.get(tool)
    if spec is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Unknown diagnostic")
    device, ip = await _device_ip(db, user, device_id)

    if _runs.locked():
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many pings and trace routes are running. Try again in a few seconds.",
        )

    await audit.record(
        db, spec["audit"],
        object_type="device", object_id=str(device.id), object_label=ip,
        detail={"ip_address": ip},
    )
    await db.commit()

    async def body():
        async with _runs:
            async for chunk in _stream(spec["argv"](ip), spec["timeout"]):
                yield chunk

    return StreamingResponse(
        body(),
        media_type="text/plain; charset=utf-8",
        # Tells nginx not to buffer, so lines arrive as they are printed.
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
    )


# ── Device web UI through the NMS server ─────────────────────────────────

class WebUiSessionRequest(BaseModel):
    scheme: Literal["http", "https"]
    port: int = Field(ge=1, le=65535)


@router.post("/{device_id}/webui-session")
async def open_webui_session(
    device_id: int,
    body: WebUiSessionRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Start (or reuse) a proxied web UI session; see app.core.webui_sessions.

    The browser then loads http://<nms host>:<proxy_port>/__nms/auth?t=<token>,
    which sets that port's session cookie and redirects to the device's page.
    Only the device's own address can be reached this way, and only by users
    who can see the device: it is not a general-purpose proxy.
    """
    device, ip = await _device_ip(db, user, device_id)
    redis = aioredis.from_url(settings.REDIS_URL)
    try:
        session = await webui_sessions.open_session(
            redis, user_id=user.id, device_id=device.id, ip=ip,
            scheme=body.scheme, port=body.port,
        )
    finally:
        await redis.aclose()
    if session is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Every web UI slot on the NMS server is in use. Try again in a few minutes.",
        )
    await audit.record(
        db, "device.webui.open",
        object_type="device", object_id=str(device.id), object_label=ip,
        detail={"ip_address": ip, "scheme": body.scheme, "port": body.port,
                "proxy_port": session["proxy_port"]},
    )
    await db.commit()
    return {
        "proxy_port": session["proxy_port"],
        "auth_path": f"/__nms/auth?t={session['token']}",
        "idle_seconds": webui_sessions.IDLE_SECONDS,
    }

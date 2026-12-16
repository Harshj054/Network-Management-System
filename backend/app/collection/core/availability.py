"""Reachability by ICMP echo, with round-trip time and loss.

Three echoes 0.2 s apart (decision 12, pre-flight P7): the device is up if
any of them answers, which is also kinder to a router that rate-limits
ICMP than the single echo before. Writes `ping_rtt_ms` (the average, only
when something answered) and `ping_loss_pct`, so both can carry thresholds
and be charted.
"""
from __future__ import annotations

import asyncio
import re

from app.collection.contract import AVAILABILITY, CollectContext, CollectResult, register
from app.collection.core.base import BaseCollector
from app.collection.snmp_helpers import _m

ECHOES = 3
INTERVAL = 0.2
WAIT = 1

_RECEIVED = re.compile(r"(\d+)\s+packets transmitted,\s+(\d+)\s+(?:packets\s+)?received")
_RTT = re.compile(r"min/avg/max\S*\s*=\s*([\d.]+)/([\d.]+)/([\d.]+)")
_TTL = re.compile(r"ttl=(\d+)", re.IGNORECASE)


def parse_ping(output: str) -> tuple[int, int, float | None, int | None]:
    """(sent, received, average rtt ms, ttl) from iputils/busybox ping output."""
    sent = received = 0
    m = _RECEIVED.search(output)
    if m:
        sent, received = int(m.group(1)), int(m.group(2))
    rtt = None
    m = _RTT.search(output)
    if m and received:
        rtt = float(m.group(2))
    t = _TTL.search(output)
    return sent, received, rtt, int(t.group(1)) if t else None


async def ping_stats(ip: str) -> tuple[int, int, float | None, int | None]:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ping", "-n", "-c", str(ECHOES), "-i", str(INTERVAL), "-W", str(WAIT), str(ip),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=ECHOES * INTERVAL + WAIT + 3)
        return parse_ping(out.decode("utf-8", errors="replace"))
    except (asyncio.TimeoutError, OSError):
        return ECHOES, 0, None, None


class AvailabilityCollector(BaseCollector):
    name = AVAILABILITY
    requires_snmp = False

    async def collect(self, ctx: CollectContext) -> CollectResult:
        sent, received, rtt, ttl = await ping_stats(ctx.device.ip)
        sent = sent or ECHOES
        alive = received > 0
        metrics = [_m(ctx.now, ctx.device.id, "ping_loss_pct",
                      round(100.0 * (sent - received) / sent, 1))]
        if rtt is not None:
            metrics.append(_m(ctx.now, ctx.device.id, "ping_rtt_ms", rtt))
        return CollectResult(reachable=alive, ttl=ttl if alive else None, metrics=metrics)


register(AvailabilityCollector())

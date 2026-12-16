"""K2 collector: WAN QoS probes (Task 8.1, RFP #35/#36).

Reads the probe operations already configured on a device (Cisco IP SLA,
Juniper RPM / any DISMAN-PING agent, Huawei NQA) and runs the NMS's own
ICMP probe towards it: ten echoes, giving RTT, loss and jitter for every
device whatever its vendor. Results become labelled metric rows
(`qos_rtt_ms`, `qos_jitter_ms`, `qos_loss_pct`, `qos_latency_ms`,
`qos_response_ms`, labels {probe, source, type, target}) and the probe list
is kept in `qos_probes`.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.collection.contract import CollectContext, CollectResult, WAN_QOS, register
from app.collection.core.base import BaseCollector, snmp_session, subtree_exists
from app.collection.snmp_helpers import SYS_OBJECT_ID_OID, _m, _snmp_str
from app.snmp import ipsla, nqa, rpm
from app.snmp.probe_result import ProbeResult, loss

NMS_ECHOES = int(os.environ.get("WAN_QOS_ECHOES", "10"))
NMS_PROBE = os.environ.get("WAN_QOS_NMS_ICMP", "1").lower() not in ("0", "false", "off", "no")
VENDOR_RECHECK = 3600     # seconds between re-reading sysObjectID / MIB presence

_TIME = re.compile(r"time[=<]([\d.]+)\s*ms")
_RECEIVED = re.compile(r"(\d+)\s+packets transmitted,\s+(\d+)\s+(?:packets\s+)?received")


def icmp_stats(output: str) -> ProbeResult:
    """RTT, loss and jitter from ping output. Jitter is the mean absolute
    difference between consecutive replies (RFC 3550 style, unsmoothed)."""
    times = [float(t) for t in _TIME.findall(output)]
    sent = received = 0
    m = _RECEIVED.search(output)
    if m:
        sent, received = int(m.group(1)), int(m.group(2))
    r = ProbeResult(source="nms", key="nms-icmp", op_type="icmp", name="NMS ICMP probe")
    sent = sent or NMS_ECHOES
    r.loss_pct = loss(sent, received)
    r.ok = received > 0
    if times:
        r.rtt_ms = round(sum(times) / len(times), 3)
        r.latency_ms = round(r.rtt_ms / 2, 3)
        diffs = [abs(b - a) for a, b in zip(times, times[1:])]
        r.jitter_ms = round(sum(diffs) / len(diffs), 3) if diffs else 0.0
        r.detail = {"rtt_min_ms": min(times), "rtt_max_ms": max(times), "replies": len(times)}
    return r


async def nms_probe(ip: str) -> ProbeResult:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ping", "-n", "-c", str(NMS_ECHOES), "-i", "0.2", "-W", "1", str(ip),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=NMS_ECHOES * 0.2 + 5)
        r = icmp_stats(out.decode("utf-8", errors="replace"))
    except (asyncio.TimeoutError, OSError):
        r = ProbeResult(source="nms", key="nms-icmp", op_type="icmp", name="NMS ICMP probe",
                        ok=False, loss_pct=100.0)
    r.target = ip
    return r


def vendor_sources(sys_oid: str | None) -> list[str]:
    oid = (sys_oid or "").strip(".")
    if oid.startswith("1.3.6.1.4.1.9."):
        return ["ipsla"]
    if oid.startswith("1.3.6.1.4.1.2636."):
        return ["rpm"]
    if oid.startswith("1.3.6.1.4.1.2011."):
        return ["nqa"]
    return ["disman"]


POLLERS = {"ipsla": ipsla.poll, "rpm": rpm.poll, "nqa": nqa.poll,
           "disman": lambda snmp: rpm.poll(snmp, source="rpm")}
PRESENCE = {"ipsla": ipsla.CTRL_ADMIN, "rpm": rpm.PING_CTL, "nqa": nqa.ADMIN_CTRL,
            "disman": rpm.PING_CTL}


class WanQosCollector(BaseCollector):
    name = WAN_QOS
    requires_snmp = False

    async def vendor_probes(self, ctx: CollectContext) -> tuple[list[ProbeResult], list[str], str | None]:
        dev = ctx.device
        st = ctx.state.setdefault("wan_qos", {})
        results, polled, error = [], [], None
        try:
            async with snmp_session(dev.ip, dev.snmp_community, timeout=4) as snmp:
                if time.monotonic() - st.get("checked", -1e9) > VENDOR_RECHECK:
                    sys_oid = await _snmp_str(snmp, SYS_OBJECT_ID_OID)
                    sources = []
                    for s in vendor_sources(sys_oid):
                        if await subtree_exists(snmp, PRESENCE[s]):
                            sources.append(s)
                    st.update(checked=time.monotonic(), sources=sources)
                for s in st.get("sources") or []:
                    results.extend(await POLLERS[s](snmp))
                    polled.append("rpm" if s == "disman" else s)
        except Exception as e:
            error = repr(e)
        return results, polled, error

    async def collect(self, ctx: CollectContext) -> CollectResult:
        dev, now = ctx.device, ctx.now
        probes: list[ProbeResult] = []
        polled: list[str] = []
        error = None
        tasks = []
        if dev.snmp_community:
            tasks.append(self.vendor_probes(ctx))
        if NMS_PROBE:
            tasks.append(nms_probe(dev.ip))
        for res in await asyncio.gather(*tasks):
            if isinstance(res, ProbeResult):
                probes.append(res)
                polled.append("nms")
            else:
                vp, vs, error = res
                probes.extend(vp)
                polled.extend(vs)
        metrics = [_m(now, dev.id, name, value, labels)
                   for p in probes for name, value, labels in p.metrics()]
        return CollectResult(metrics=metrics, error=error,
                             extras={"probes": [p.as_dict() for p in probes], "polled": polled})

    async def apply(self, session, device, result: CollectResult, at: datetime) -> bool:
        await save_probes(session, device.id, (result.extras or {}).get("probes") or [],
                          (result.extras or {}).get("polled") or [], at)
        return False


async def save_probes(session, device_id: int, probes: list[dict], polled: list[str],
                      at: datetime) -> None:
    from app.models.telemetry import QosProbe
    seen: dict[str, set[str]] = {s: set() for s in polled}
    for p in probes:
        seen.setdefault(p["source"], set()).add(p["key"])
        values = {k: p.get(k) for k in ("rtt_ms", "jitter_ms", "loss_pct", "latency_ms",
                                        "response_ms") if p.get(k) is not None}
        if p.get("detail"):
            values["detail"] = p["detail"]
        stmt = pg_insert(QosProbe).values(
            device_id=device_id, source=p["source"], probe_key=p["key"][:160],
            name=(p.get("name") or None) and p["name"][:160], op_type=p.get("op_type") or "other",
            target=(p.get("target") or None) and p["target"][:255], last_ok=p.get("ok"),
            last_values=values, first_seen=at, last_seen=at)
        await session.execute(stmt.on_conflict_do_update(
            constraint="uq_qos_probe",
            set_={"name": stmt.excluded.name, "op_type": stmt.excluded.op_type,
                  "target": stmt.excluded.target, "last_ok": stmt.excluded.last_ok,
                  "last_values": stmt.excluded.last_values, "last_seen": stmt.excluded.last_seen}))
    # A probe that was removed from the device disappears once its source
    # has been read successfully without it.
    for source, keys in seen.items():
        q = delete(QosProbe).where(QosProbe.device_id == device_id, QosProbe.source == source)
        if keys:
            q = q.where(QosProbe.probe_key.notin_(keys))
        await session.execute(q)


register(WanQosCollector())

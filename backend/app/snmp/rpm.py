"""Juniper RPM tests, and any agent's DISMAN-PING-MIB tests (Task 8.1).

Juniper publishes RPM tests through the standard DISMAN-PING-MIB control
and results tables (indexed by owner and test name), with its own probe
type identifiers under jnxPingProbeTypes. Column numbers here were checked
against DISMAN-PING-MIB (RFC 4560).
"""
from __future__ import annotations

import math

from app.snmp.probe_result import APPLICATION_OPS, ProbeResult, loss
from app.snmp.tables import ip_text, num, split_strings, text, walk_table

PING_CTL = "1.3.6.1.2.1.80.1.2.1"       # 4 targetAddress, 16 type, 17 descr
PING_RESULTS = "1.3.6.1.2.1.80.1.3.1"   # 1 operStatus 3 target 4 min 5 max 6 avg 7 responses 8 sent 9 sumSq
RESULT_COLS = (1, 3, 4, 5, 6, 7, 8, 9)

STD_TYPES = {"1.3.6.1.2.1.80.3.1": "icmp", "1.3.6.1.2.1.80.3.2": "udp",
             "1.3.6.1.2.1.80.3.3": "other", "1.3.6.1.2.1.80.3.4": "tcp"}
# jnxPingProbeTypes (JUNIPER-PING-MIB), last arc -> operation.
JNX_TYPES_ROOT = "1.3.6.1.4.1.2636.3.7.2"
JNX_TYPES = {1: "icmp", 2: "http", 3: "http", 4: "dns", 5: "other", 6: "udp", 7: "tcp",
             8: "icmp", 9: "udp", 10: "udp-jitter", 11: "icmp-jitter"}


def op_type(v) -> str:
    oid = text(v) or ""
    oid = oid.strip(".")
    if oid in STD_TYPES:
        return STD_TYPES[oid]
    if oid.startswith(JNX_TYPES_ROOT + "."):
        try:
            return JNX_TYPES.get(int(oid.rsplit(".", 1)[1]), "other")
        except ValueError:
            return "other"
    return "other"


def parse(ctl: dict, results: dict, source: str = "rpm") -> list[ProbeResult]:
    out = []
    for idx, row in sorted(ctl.items()):
        names = split_strings(idx, 2)
        if names is None:
            continue
        (owner, test), _ = names
        res = results.get(idx) or {}
        op = op_type(row.get(16))
        r = ProbeResult(source=source, key=f"{owner}/{test}", name=text(row.get(17)) or test,
                        op_type=op, target=ip_text(res.get(3)) or ip_text(row.get(4)))
        sent, got = num(res.get(8)), num(res.get(7))
        avg = num(res.get(6))
        if sent:
            r.loss_pct = loss(sent, got)
            r.ok = bool(got)
        if got:
            r.rtt_ms = avg
            sumsq = num(res.get(9))
            if sumsq is not None and avg is not None:
                var = sumsq / got - avg * avg
                # RTT standard deviation: the agent has no jitter figure,
                # and successive-difference jitter needs per-probe history.
                r.jitter_ms = round(math.sqrt(var), 3) if var > 0 else 0.0
            if op in APPLICATION_OPS:
                r.response_ms = avg
            r.detail = {"rtt_min_ms": num(res.get(4)), "rtt_max_ms": num(res.get(5))}
        out.append(r)
    return out


async def poll(snmp, source: str = "rpm") -> list[ProbeResult]:
    ctl = await walk_table(snmp, PING_CTL, (4, 16, 17))
    if not ctl:
        return []
    results = await walk_table(snmp, PING_RESULTS, RESULT_COLS)
    return parse(ctl, results, source)

"""Cisco IP SLA operations (CISCO-RTTMON-MIB), Task 8.1.

Operations are found by walking rttMonCtrlAdminTable; results come from
rttMonLatestRttOperTable (every operation's completion time and sense) and,
for UDP/ICMP jitter operations, rttMonLatestJitterOperTable.
"""
from __future__ import annotations

from app.snmp.probe_result import APPLICATION_OPS, ProbeResult, loss
from app.snmp.tables import ip_text, num, text, walk_table

RTTMON = "1.3.6.1.4.1.9.9.42"
CTRL_ADMIN = f"{RTTMON}.1.2.1.1"        # 2 owner, 3 tag, 4 rttType
ECHO_ADMIN = f"{RTTMON}.1.2.2.1"        # 2 targetAddress
LATEST_RTT = f"{RTTMON}.1.2.10.1"       # 1 completionTime (ms), 2 sense
LATEST_JITTER = f"{RTTMON}.1.5.2.1"
JITTER_COLS = {"num_rtt": 1, "rtt_sum": 2, "rtt_min": 4, "rtt_max": 5,
               "loss_sd": 26, "loss_ds": 27, "mia": 29, "sense": 31,
               "avg_jitter": 46, "avg_sd_jitter": 47, "avg_ds_jitter": 48,
               "ow_avg_sd": 49, "ow_avg_ds": 50}

RTT_TYPES = {1: "icmp", 2: "icmp", 5: "udp", 6: "tcp", 7: "http", 8: "dns", 9: "udp-jitter",
             11: "dhcp", 12: "ftp", 16: "icmp-jitter"}
SENSE_OK = 1


def parse(ctrl: dict, echo: dict, latest: dict, jitter: dict) -> list[ProbeResult]:
    out = []
    for idx, row in sorted(ctrl.items(), key=lambda kv: kv[0]):
        rtt_type = int(num(row.get(4)) or 0)
        op = RTT_TYPES.get(rtt_type, "other")
        r = ProbeResult(source="ipsla", key=idx, op_type=op,
                        name=text(row.get(3)) or text(row.get(2)),
                        target=ip_text((echo.get(idx) or {}).get(2)))
        lr = latest.get(idx) or {}
        sense = num(lr.get(2))
        if sense is not None:
            r.ok = int(sense) == SENSE_OK
        completion = num(lr.get(1))
        if op in ("udp-jitter", "icmp-jitter") and idx in jitter:
            j = jitter[idx]
            g = {k: num(j.get(c)) for k, c in JITTER_COLS.items()}
            n = g["num_rtt"] or 0
            if n:
                r.rtt_ms = g["rtt_sum"] / n if g["rtt_sum"] is not None else None
            lost = sum(v or 0 for v in (g["loss_sd"], g["loss_ds"], g["mia"]))
            r.loss_pct = loss(n + lost, n) if (n + lost) else None
            r.jitter_ms = g["avg_jitter"]
            ow = [v for v in (g["ow_avg_sd"], g["ow_avg_ds"]) if v]
            r.latency_ms = sum(ow) / len(ow) if ow else None
            if g["sense"] is not None:
                r.ok = int(g["sense"]) == SENSE_OK
            r.detail = {"jitter_sd_ms": g["avg_sd_jitter"], "jitter_ds_ms": g["avg_ds_jitter"],
                        "rtt_min_ms": g["rtt_min"], "rtt_max_ms": g["rtt_max"]}
        elif completion is not None and r.ok is not False:
            if op in APPLICATION_OPS:
                r.response_ms = completion
            r.rtt_ms = completion
        if op == "icmp" and r.ok is not None:
            r.loss_pct = 0.0 if r.ok else 100.0
        out.append(r)
    return out


async def poll(snmp) -> list[ProbeResult]:
    ctrl = await walk_table(snmp, CTRL_ADMIN, (2, 3, 4))
    if not ctrl:
        return []
    echo = await walk_table(snmp, ECHO_ADMIN, (2,))
    latest = await walk_table(snmp, LATEST_RTT, (1, 2))
    has_jitter = any(int(num(r.get(4)) or 0) in (9, 16) for r in ctrl.values())
    jitter = await walk_table(snmp, LATEST_JITTER, tuple(JITTER_COLS.values())) if has_jitter else {}
    return parse(ctrl, echo, latest, jitter)

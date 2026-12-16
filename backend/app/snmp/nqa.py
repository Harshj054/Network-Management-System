"""Huawei NQA test instances (NQA-MIB), Task 8.1.

The NQA admin table is indexed like DISMAN-PING (owner, test name). Huawei
VRP also mirrors NQA ICMP/TCP/UDP/HTTP/DNS/FTP results into the standard
DISMAN-PING results table, which is what is read here for RTT and loss;
jitter instances add nqaJitterStatsTable.

The NQA-MIB column numbers below come from Huawei's published MIB
reference and have not been checked against a live VRP agent: they are
kept in one place so they can be corrected without touching the parser.
"""
from __future__ import annotations

from app.snmp import rpm
from app.snmp.probe_result import ProbeResult, loss
from app.snmp.tables import num, split_strings, text, walk_table

NQA = "1.3.6.1.4.1.2011.5.25.111"
ADMIN_CTRL = f"{NQA}.2.1.1"             # 3 tag, 4 type
TYPE_NAMES = {1: "tcp", 2: "udp", 3: "udp-jitter", 4: "icmp", 5: "http", 6: "ftp", 7: "dns",
              8: "other", 9: "dhcp", 10: "other", 11: "other", 12: "icmp-jitter"}
JITTER_STATS = f"{NQA}.4.3.1"
JITTER_COLS = {"num_rtt": 3, "rtt_sum": 4, "loss_sd": 26, "loss_ds": 27, "avg_jitter": 33,
               "ow_avg_sd": 37, "ow_avg_ds": 38}


def parse(admin: dict, ping_ctl: dict, ping_results: dict, jitter: dict) -> list[ProbeResult]:
    base = {r.key: r for r in rpm.parse(ping_ctl, ping_results, source="nqa")}
    out = []
    for idx, row in sorted(admin.items()):
        names = split_strings(idx, 2)
        if names is None:
            continue
        (owner, test), _ = names
        key = f"{owner}/{test}"
        r = base.pop(key, None) or ProbeResult(source="nqa", key=key)
        r.name = text(row.get(3)) or r.name or test
        t = num(row.get(4))
        if t is not None:
            r.op_type = TYPE_NAMES.get(int(t), r.op_type)
        # The jitter table adds a results index after the test name; the
        # newest row (highest index) is the latest completed run.
        rows = sorted((k for k in jitter if k.startswith(idx + ".")),
                      key=lambda k: [int(x) for x in k.split(".")])
        if rows:
            j = jitter[rows[-1]]
            g = {k: num(j.get(c)) for k, c in JITTER_COLS.items()}
            n = g["num_rtt"] or 0
            lost = (g["loss_sd"] or 0) + (g["loss_ds"] or 0)
            if n:
                r.rtt_ms = g["rtt_sum"] / n if g["rtt_sum"] is not None else r.rtt_ms
                r.ok = True
            if n + lost:
                r.loss_pct = loss(n + lost, n)
            r.jitter_ms = g["avg_jitter"] if g["avg_jitter"] is not None else r.jitter_ms
            ow = [v for v in (g["ow_avg_sd"], g["ow_avg_ds"]) if v]
            r.latency_ms = sum(ow) / len(ow) if ow else r.latency_ms
        out.append(r)
    out.extend(base.values())
    return out


async def poll(snmp) -> list[ProbeResult]:
    admin = await walk_table(snmp, ADMIN_CTRL, (3, 4))
    if not admin:
        return []
    ping_ctl = await walk_table(snmp, rpm.PING_CTL, (4, 16, 17))
    ping_results = await walk_table(snmp, rpm.PING_RESULTS, rpm.RESULT_COLS) if ping_ctl else {}
    has_jitter = any(TYPE_NAMES.get(int(num(r.get(4)) or 0)) in ("udp-jitter", "icmp-jitter")
                     for r in admin.values())
    jitter = await walk_table(snmp, JITTER_STATS, tuple(JITTER_COLS.values())) if has_jitter else {}
    return parse(admin, ping_ctl, ping_results, jitter)

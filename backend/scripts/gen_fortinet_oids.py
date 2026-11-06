#!/usr/bin/env python3
"""Regenerate app/snmp/fortinet_oids.py from the vendored Fortinet MIBs.

    ./venv/bin/python scripts/gen_fortinet_oids.py

Run this after dropping a newer FORTINET-*.mib into backend/mibs/. The
generated module is committed so the application never parses a MIB at
runtime, but it is never hand-edited -- change the MIBs and re-run.
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from compile_mib import parse  # noqa: E402

MIBS = sorted((HERE.parent / "mibs").glob("FORTINET-*.mib"))
OUT = HERE.parent / "app" / "snmp" / "fortinet_oids.py"

# `fgt60F` -> "FortiGate 60F". Longest prefix wins, so fgvm is matched before fgv.
FAMILIES = [
    ("ffvm", "FortiFirewall-VM"),
    ("fgvm", "FortiGate-VM"),
    ("fgr", "FortiGate Rugged"),
    ("fgv", "FortiGate-VM"),
    ("fgt", "FortiGate"),
    ("fwf", "FortiWiFi"),
    ("ffw", "FortiFirewall"),
    ("fos", "FortiGate"),   # fosVM64 et al are FortiGate VM images
    ("fgt", "FortiGate"),
    ("fr", "FortiGate Rugged"),
    ("fg", "FortiGate"),
    ("fw", "FortiWiFi"),
]

# The objects the poller reads. Everything else in the MIB stays available to
# the MIB browser but is not polled -- a FortiGate exposes 1500+ objects and
# almost none of them are worth a sample every cycle.
POLLED = [
    "fnSysSerial", "fgSysVersion", "fgSysMgmtVdom", "fgSysCpuUsage",
    "fgSysMemUsage", "fgSysMemCapacity", "fgSysDiskUsage", "fgSysDiskCapacity",
    "fgSysSesCount", "fgSysLowMemUsage", "fgSysLowMemCapacity", "fgSysUpTime",
    "fgSysRebootReason", "fgSysNpuSesCount", "fgSysVersionAv", "fgSysVersionIps",
    "fgSysVersionAvEt", "fgSysVersionIpsEt", "fgVdNumber", "fgVdMaxVdoms",
    "fgHaSystemMode", "fgHwSensorCount",
    "fgHwSensorEntName", "fgHwSensorEntValue", "fgHwSensorEntAlarmStatus",
    "fgVdEntName", "fgIntfEntVdom",
]


def model_label(symbol: str) -> str:
    for prefix, family in FAMILIES:
        if symbol.lower().startswith(prefix):
            rest = symbol[len(prefix):]
            return f"{family} {rest}" if rest else family
    return symbol


def main() -> None:
    raw, oids = parse([str(p) for p in MIBS])

    models = {}
    for name, oid in oids.items():
        m = re.fullmatch(r"1\.3\.6\.1\.4\.1\.12356\.101\.1\.(\d+)", oid)
        if m:
            models[m.group(1)] = model_label(name)

    polled = {n: oids[n] for n in POLLED if n in oids}
    missing = [n for n in POLLED if n not in oids]
    if missing:
        raise SystemExit(f"MIB no longer defines: {missing}")

    lines = [
        '"""Fortinet OIDs, generated from backend/mibs/FORTINET-*.mib.',
        "",
        "Do not edit by hand -- run scripts/gen_fortinet_oids.py instead.",
        f"Generated from: {', '.join(p.name for p in MIBS)}",
        '"""',
        "",
        "# IANA enterprise number for Fortinet, Inc. Note this is 12356, not the",
        "# 3224 that is sometimes mistaken for it -- 3224 is NetScreen.",
        'ENTERPRISE = "12356"',
        'FORTINET_ROOT = "1.3.6.1.4.1.12356"',
        'FORTIGATE_ROOT = "1.3.6.1.4.1.12356.101"',
        "",
        "# sysObjectID under fgModel (.101.1.<n>) identifies the hardware model.",
        f"# {len(models)} models as of this MIB.",
        "MODELS = {",
    ]
    lines += [f'    "{k}": "{v}",' for k, v in sorted(models.items(), key=lambda kv: int(kv[0]))]
    lines += ["}", "", "# Objects the poller reads. Scalars need a '.0' suffix appended.", "OID = {"]
    lines += [f'    "{k}": "{v}",' for k, v in sorted(polled.items())]
    lines += ["}", ""]

    OUT.write_text("\n".join(lines))
    print(f"wrote {OUT.relative_to(HERE.parent)}: {len(models)} models, {len(polled)} polled objects")


if __name__ == "__main__":
    main()

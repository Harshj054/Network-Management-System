"""SNMP OIDs and helpers shared by the legacy poll loop and the collectors.

Moved verbatim out of poller_worker.py so the legacy `poll_device()` and the
per-component collectors in app.collection.core build metric rows with the
very same code. `_m()` in particular must not change: `label_hash` is part of
the metrics primary key, so any difference in how a label is serialised
would split a series' history in two.
"""
import hashlib
import json
import re

from app.snmp import fortinet

CPU_OIDS = [
    ("1.3.6.1.4.1.9.2.1.58.0", "direct"),
    ("1.3.6.1.4.1.2021.11.11.0", "invert"),
    ("1.3.6.1.2.1.25.3.3.1.2.1", "direct"),
]
MEM_OIDS_UCD = [
    ("1.3.6.1.4.1.2021.4.5.0", "1.3.6.1.4.1.2021.4.6.0", "1.3.6.1.4.1.2021.4.14.0", "1.3.6.1.4.1.2021.4.15.0"),
]
# Two uptimes, and they are not the same measurement.
#
# sysUpTime is defined as the time since the *network management portion* of
# the system was re-initialised -- on a Linux host that is when snmpd last
# started, not when the machine booted. Enabling SNMP on a server that has
# been up for months therefore reports minutes. Measured across the estate,
# 8 of 15 SNMP devices were under-reporting this way, one of them by 480
# days.
#
# hrSystemUptime is the host's own uptime, which is what the page means by
# the word. It is part of Host Resources, so a firewall, a printer and some
# Windows agents do not answer it at all -- hence the fallback rather than a
# replacement. Both are TimeTicks (hundredths of a second), so the stored
# unit is identical either way and history stays comparable.
HR_SYSTEM_UPTIME_OID = "1.3.6.1.2.1.25.1.1.0"
UPTIME_OID = "1.3.6.1.2.1.1.3.0"
SYS_DESCR_OID = "1.3.6.1.2.1.1.1.0"
SYS_OBJECT_ID_OID = "1.3.6.1.2.1.1.2.0"
SYS_NAME_OID = "1.3.6.1.2.1.1.5.0"
SYS_LOCATION_OID = "1.3.6.1.2.1.1.6.0"

# IANA enterprise numbers, used only when sysDescr does not name the vendor.
_ENTERPRISE_VENDORS = {
    "9": "Cisco", "11": "HP", "23": "Novell", "42": "Oracle", "43": "3Com",
    "171": "D-Link", "207": "Allied Telesis", "232": "HP", "253": "Xerox",
    "311": "Microsoft", "318": "APC", "343": "Intel", "367": "Ricoh",
    "641": "Lexmark", "674": "Dell", "789": "NetApp", "1248": "Epson",
    "1588": "Brocade", "1602": "Canon", "1991": "Foundry", "2011": "Huawei",
    "2021": "Linux", "2435": "Brother", "2636": "Juniper", "3224": "NetScreen",
    "4526": "Netgear", "5951": "NetScaler", "6027": "Dell", "6486": "Alcatel",
    "6876": "VMware", "8072": "Linux", "9694": "Zyxel", "10002": "Ubiquiti",
    "12356": "Fortinet", "14988": "MikroTik", "25506": "H3C",
    "25977": "Kyocera", "30065": "Arista", "41112": "Ubiquiti",
}

# ENTITY-MIB. entPhysicalModelName on the chassis row is the vendor's own
# model string -- the only generic source of a model there is, and the only
# one that does not involve guessing at sysDescr's free text.
ENT_MODEL_OID = "1.3.6.1.2.1.47.1.1.1.1.13"
# Printers put their model in hrDeviceDescr instead; the Printer MIB's
# presence is what distinguishes a printer from a host that happens to have
# a print driver installed. The probe walks the MIB's root rather than a
# named object inside it -- the LaserJet on this estate does not implement
# prtGeneralConfigChanges, so testing for that would have missed it.
HR_DEVICE_DESCR_OID = "1.3.6.1.2.1.25.3.2.1.3"

# Host Resources software tables. Both are large enough on a general-purpose
# server that how they are walked decides whether they can be read at all:
# hrSWRunTable had 1481 rows on the first Ubuntu host to be polled.
HR_SW_RUN_NAME_OID = "1.3.6.1.2.1.25.4.2.1.2"
HR_SW_RUN_STATUS_OID = "1.3.6.1.2.1.25.4.2.1.7"
HR_SW_PERF_CPU_OID = "1.3.6.1.2.1.25.5.1.1.1"
HR_SW_PERF_MEM_OID = "1.3.6.1.2.1.25.5.1.1.2"
HR_SW_INSTALLED_OID = "1.3.6.1.2.1.25.6.3.1.2"
PRINTER_MIB_OID = "1.3.6.1.2.1.43"

# ── Interface table (IF-MIB) ──────────────────────────────────────────────
#
# Two columns exist for most of what we want, because the originals were
# defined when a fast link was 10 Mbit/s:
#
#   ifDescr  vs ifName       a FortiGate answers ifDescr with empty strings
#                            for all 30 of its interfaces and puts the real
#                            names (wan1, dmz, internal1) in ifName.
#   ifSpeed  vs ifHighSpeed  ifSpeed is a 32-bit bit/s gauge and saturates
#                            at 4.29 Gbit/s; ifHighSpeed reports Mbit/s.
#   ifInOctets vs ifHCInOctets
#                            the 32-bit counter holds 4.29 GB, which a
#                            gigabit link fills in 34 seconds -- well inside
#                            one poll cycle, so any rate derived from it is
#                            a guess. The 64-bit column is the real source
#                            for bandwidth and the 32-bit one is a fallback.
#
# None of the newer columns is universal: a Windows Server 2012 host here
# answers ifName, ifHighSpeed and ifHCInOctets with a single null row, and
# another host raises noSuchName for ifHCInOctets outright. Every one of
# them is read through _snmp_walk_under and treated as optional.
IF_DESCR_OID = "1.3.6.1.2.1.2.2.1.2"
IF_OPER_STATUS_OID = "1.3.6.1.2.1.2.2.1.8"
IF_IN_OID = "1.3.6.1.2.1.2.2.1.10"
IF_OUT_OID = "1.3.6.1.2.1.2.2.1.16"
IF_ERR_IN_OID = "1.3.6.1.2.1.2.2.1.14"
IF_ERR_OUT_OID = "1.3.6.1.2.1.2.2.1.20"
IF_SPEED_OID = "1.3.6.1.2.1.2.2.1.5"
IF_NAME_OID = "1.3.6.1.2.1.31.1.1.1.1"
IF_HIGH_SPEED_OID = "1.3.6.1.2.1.31.1.1.1.15"
IF_HC_IN_OID = "1.3.6.1.2.1.31.1.1.1.6"
IF_HC_OUT_OID = "1.3.6.1.2.1.31.1.1.1.10"



def _vendor_from_sys_object_id(value: str | None) -> str | None:
    """Map an sysObjectID under .1.3.6.1.4.1.<n> to a vendor name."""
    if not value:
        return None
    m = re.search(r"1\.3\.6\.1\.4\.1\.(\d+)", value)
    return _ENTERPRISE_VENDORS.get(m.group(1)) if m else None


# Vendors whose presence, combined with a Printer-MIB answer, settles the
# question. A Windows host with a print driver installed also has rows in
# hrDeviceDescr mentioning printers, so the Printer MIB itself is the test.
_PRINTER_VENDORS = {
    "HP", "Brother", "Canon", "Epson", "Lexmark", "Ricoh", "Kyocera", "Xerox",
}
# Enterprises that only ever ship network infrastructure. sysServices then
# separates a router from a switch.
_NETWORK_VENDORS = {
    "Cisco", "Juniper", "Arista", "MikroTik", "H3C", "Huawei", "Netgear",
    "Zyxel", "Ubiquiti", "D-Link", "Foundry", "Brocade", "Alcatel",
    "Allied Telesis", "NetScreen", "3Com",
}


def infer_device_type(vendor, os_info, sys_descr, sys_object_id, sys_services, is_printer):
    """Best-effort role for a device nobody has classified yet.

    Only ever called when device_type is NULL. An operator's choice is never
    overwritten, and the function returns None rather than guessing when the
    evidence does not support a call -- an unclassified device is better
    than a confidently wrong one.

    sysServices is the RFC 1213 bitmask: bit (L-1) set means the device
    offers services at OSI layer L.
    """
    if fortinet.is_fortinet(sys_object_id):
        return "firewall"
    if is_printer or (vendor in _PRINTER_VENDORS and sys_descr
                      and re.search(r"jet|printer|laser", sys_descr, re.I)):
        return "printer"

    text = f"{os_info or ''} {sys_descr or ''}"
    if re.search(r"windows server|server \d{4}", text, re.I):
        return "server"
    if re.search(r"\bwindows\b", text, re.I):
        return "pc"
    if re.search(r"linux|ubuntu|debian|centos|red hat|freebsd|unix", text, re.I):
        # Everything here is a service host rather than someone's desktop;
        # a Linux workstation would need evidence we do not have.
        return "server"

    if vendor in _NETWORK_VENDORS and sys_services is not None:
        layer3 = bool(sys_services & 0b100)
        return "router" if layer3 else "switch"
    return None


async def _snmp_str(snmp, oid: str) -> str | None:
    """GET a single OID and return it as text, or None if absent/empty."""
    try:
        r = await snmp.get(oid)
    except Exception:
        return None
    if not r or r[0].value is None:
        return None
    val = r[0].value
    if isinstance(val, bytes):
        val = val.decode("utf-8", errors="replace")
    val = str(val).replace(chr(0), "").strip()
    return val or None


# ── SNMP helpers ──

async def _snmp_get(snmp, oid: str) -> float | None:
    try:
        result = await snmp.get(oid)
        if result and result[0].value is not None:
            return float(result[0].value)
    except Exception:
        pass
    return None


async def _snmp_walk(snmp, oid_prefix: str) -> list:
    try:
        return await snmp.walk(oid_prefix)
    except Exception:
        return []


async def _snmp_walk_under(snmp, oid_prefix: str) -> list:
    """Walk, keeping only rows that are genuinely inside the subtree.

    A GETNEXT walk of an OID the agent does not implement does not come back
    empty. It comes back with one row, at the requested OID, carrying a null
    value -- the endOfMibView marker. `_snmp_walk` passes that straight
    through, so "did this walk return anything?" is not a test of whether the
    MIB exists: probing the Printer MIB that way reported every Linux server
    in the estate as a printer.

    Two conditions, because either alone is insufficient: the row has to be
    inside the subtree (a walk can also run on past the end of it) and it has
    to carry a value. Anywhere the answer drives a decision rather than being
    zipped by index, use this instead of `_snmp_walk`.
    """
    return _rows_under(oid_prefix, await _snmp_walk(snmp, oid_prefix))


def _rows_under(oid_prefix: str, rows: list) -> list:
    """Keep only value-bearing rows genuinely inside the subtree.

    Two conditions, because either alone is insufficient: the row has to be
    inside the subtree (a walk can also run on past the end of it) and it has
    to carry a value (an unimplemented subtree answers with one null row at
    the requested OID).
    """
    prefix = oid_prefix.lstrip(".")
    out = []
    for r in rows:
        if r.value is None:
            continue
        oid = str(r.oid).lstrip(".")
        if oid == prefix or oid.startswith(prefix + "."):
            out.append(r)
    return out


async def _snmp_bulk_walk(snmp, oid_prefix: str) -> list:
    """Walk a subtree with GETBULK, falling back to GETNEXT.

    GETNEXT costs one round trip per row. That is survivable on a 60-row
    interface table and not survivable on the Host Resources software ones:
    on a server with 1481 entries in hrSWRunTable, no single column ever
    finished inside the request timeout, so `_snmp_walk` returned [] every
    cycle and the Processes and Software tabs were indistinguishable from an
    agent that does not implement the MIB. The same three subtrees over
    GETBULK answered 1481, 1481 and 853 rows in 3.4s, 3.3s and 2.2s.

    SNMPv1 has no GETBULK, so a failure falls back rather than giving up.
    """
    try:
        return await snmp.bulk_walk(oid_prefix)
    except Exception:
        return await _snmp_walk(snmp, oid_prefix)


async def _snmp_bulk_walk_under(snmp, oid_prefix: str) -> list:
    """`_snmp_walk_under`'s filtering over a GETBULK walk."""
    return _rows_under(oid_prefix, await _snmp_bulk_walk(snmp, oid_prefix))


async def _snmp_walk_pairs(snmp, oid_prefix: str) -> list[tuple]:
    """Walk, returning (varbind, decoded-string) so callers keep the index."""
    return [(r, _val(r)) for r in await _snmp_walk_under(snmp, oid_prefix)]


def _sanitize(s: str) -> str:
    """Strip null bytes and other characters PostgreSQL/JSONB can't store."""
    return s.replace(chr(0), "") if s else s


def _val(r):
    v = r.value
    if v is None:
        return None
    raw = v.decode("utf-8", errors="replace") if isinstance(v, bytes) else str(v)
    return _sanitize(raw)


def _fval(r):
    try:
        return float(r.value) if r.value is not None else None
    except (ValueError, TypeError):
        return None


def _by_index(rows) -> dict:
    """Index a table walk by its final OID component.

    Every column of the IF-MIB tables is keyed by ifIndex, and the Host
    Resources software columns by hrSWRunIndex; either way that key is the
    last element of each returned OID. Pairing columns on it rather than on
    their position in the walk is what makes a partially-implemented or
    shifting table safe to read: a column the agent does not answer simply
    contributes no entries instead of shifting every later row by one.
    """
    out = {}
    for r in rows:
        if r.value is None:
            continue
        out[str(r.oid).rstrip(".").rsplit(".", 1)[-1]] = r
    return out


def _m(now, device_id, name, value, labels=None):
    lbl = {k: (_sanitize(v) if isinstance(v, str) else v) for k, v in (labels or {}).items()}
    lh = hashlib.md5(json.dumps(lbl, sort_keys=True).encode()).hexdigest()[:16] if lbl else ""
    return {"timestamp": now, "device_id": device_id, "metric_name": name, "metric_value": value, "labels": lbl, "label_hash": lh}

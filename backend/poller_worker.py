"""
Independent async SNMP poller daemon with deep metrics collection.

Run:  python poller_worker.py
      python poller_worker.py --interval 30
"""

import argparse
import asyncio
import fcntl
import hashlib
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import aiosnmp
import redis.asyncio as aioredis
from sqlalchemy import select, insert, delete, tuple_, update

from app.core.config import settings
from discovery_worker import parse_os_info, parse_sys_descr, ping_host, guess_os_from_ttl
from app.core.database import AsyncSessionLocal
from app.core.security import decrypt_value
from app.models.device import Device
from app.models.credential import Credential
from app.models.device_credential import device_credentials
from app.models.installed_software import InstalledSoftware
from app.models.metric import Metric
from app.models.alert_rule import AlertRule
from app.models.active_alert import ActiveAlert
from app.models.availability import DeviceStateChange, PollerRun
from app.snmp import fortinet, printer

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("poller")

_LOCK_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "storage", "poller.lock")
_lock_file = None  # kept open for the process lifetime; flock releases on process exit/crash


def acquire_singleton_lock() -> None:
    """Exit immediately if another poller instance already holds the lock."""
    global _lock_file
    os.makedirs(os.path.dirname(_LOCK_PATH), exist_ok=True)
    _lock_file = open(_LOCK_PATH, "w")
    try:
        fcntl.flock(_lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.error(f"Another poller instance is already running (lock held at {_LOCK_PATH}) — exiting")
        sys.exit(1)
    _lock_file.write(str(os.getpid()))
    _lock_file.flush()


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

_fail_counts: dict[int, int] = {}
FAIL_THRESHOLD = 3

# Row id of this process's entry in poller_runs. Every cycle bumps its
# last_seen_at, so [started_at, last_seen_at] is the interval this poller
# can honestly claim to have been watching. The gaps between runs are what
# availability has to exclude -- otherwise our own restart is recorded as
# every device in the estate going down at once.
_poller_run_id: int | None = None


async def open_observation_window() -> None:
    """Start this process's entry in poller_runs."""
    global _poller_run_id
    now = datetime.now(timezone.utc)
    try:
        async with AsyncSessionLocal() as session:
            run = PollerRun(pid=os.getpid(), started_at=now, last_seen_at=now, cycles=0)
            session.add(run)
            await session.commit()
            _poller_run_id = run.id
            log.info(f"Observation window {run.id} opened")
    except Exception as e:
        # Availability loses fidelity without it, but monitoring must not
        # stop because the bookkeeping table is unavailable.
        log.warning(f"Could not open observation window: {e!r}")


async def touch_observation_window() -> None:
    """Extend this process's window to now. Called once per cycle."""
    if _poller_run_id is None:
        return
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(
                update(PollerRun)
                .where(PollerRun.id == _poller_run_id)
                .values(last_seen_at=datetime.now(timezone.utc),
                        cycles=PollerRun.cycles + 1)
            )
            await session.commit()
    except Exception as e:
        log.debug(f"Could not extend observation window: {e!r}")

# Bounds on the per-cycle fan-out. Without them the poller starts one SNMP
# session and one forked `ping` for every device at once -- 1017 of each here
# -- and the event loop cannot service the replies inside the 4s SNMP
# timeout. Walks then die part-way, so a healthy device yields a few metric
# families one cycle and a different few the next. Remote hosts lose that
# race first, which looks like "that device is missing data" when the real
# cause is local contention.
# 64 was far too low. Slow agents hold a slot for the whole of their poll --
# a laptop with a 216-process table takes over two minutes -- so a small pool
# turns into a queue and the cycle stretched to 760s, worse than the 178s it
# replaced. The contention that corrupted walks came mostly from polling all
# 1017 devices including ~535 dead ones while simultaneously forking 1017
# pings; with dead hosts skipped and pings in their own bounded phase, a much
# wider SNMP pool is safe.
# Sized above the live-device count on purpose. Once unreachable hosts are
# skipped only ~470 devices are polled, so a pool wider than that puts them
# all in one wave and the cycle costs the slowest single device rather than
# a multiple of it. Measured: 64 -> 760s, 256 -> 169s, 512 -> one wave.
# The contention that used to corrupt walks came from polling all 1017
# including the dead ones while simultaneously forking 1017 pings; pings now
# run in their own bounded phase, so width here is cheap.
SNMP_CONCURRENCY = int(os.environ.get("POLLER_SNMP_CONCURRENCY", "512"))
PING_CONCURRENCY = int(os.environ.get("POLLER_PING_CONCURRENCY", "128"))

# The process table is four walks over every running process, plus the
# installed-package list -- the most expensive thing a poll does and the
# least time-sensitive. Sampling it every Nth cycle keeps the Processes and
# Software tabs populated without letting them crowd out interfaces and
# storage on slow agents.
PROCESS_EVERY_N_CYCLES = int(os.environ.get("POLLER_PROCESS_EVERY_N_CYCLES", "10"))
_cycle_number = 0


async def ping_host(ip: str, timeout: int = 1) -> bool:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ping", "-c", "1", "-W", str(timeout), str(ip),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        rc = await asyncio.wait_for(proc.wait(), timeout=timeout + 2)
        return rc == 0
    except (asyncio.TimeoutError, OSError):
        return False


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


# ── Main device poll ──

async def poll_device(
    ip: str, community: str, device_id: int, with_processes: bool = True
) -> tuple[list[dict], dict]:
    """Poll one device.

    Returns (metrics, extras). `extras` carries the non-numeric things a poll
    learns -- sysObjectID, vendor-reported facts, a model the agent named
    outright -- which the fingerprint stage writes to the device row. They
    come back from here rather than being re-read there because the session
    is already open and the agent has already been woken up.
    """
    metrics = []
    extras: dict = {"attributes": {}, "identity": {}, "sys_object_id": None}
    now = datetime.now(timezone.utc)

    try:
        async with aiosnmp.Snmp(host=ip, community=community, port=161, timeout=4, retries=1) as snmp:
            extras["sys_object_id"] = await _snmp_str(snmp, SYS_OBJECT_ID_OID)
            # ── Aggregate CPU ──
            cpu_found = False
            for oid, mode in CPU_OIDS:
                val = await _snmp_get(snmp, oid)
                if val is not None:
                    cpu = (100.0 - val) if mode == "invert" else val
                    metrics.append(_m(now, device_id, "cpu_utilization", cpu))
                    cpu_found = True
                    break

            # ── Per-core CPU via hrProcessorLoad walk ──
            cpu_rows = await _snmp_walk(snmp, "1.3.6.1.2.1.25.3.3.1.2")
            core_vals = []
            for i, r in enumerate(cpu_rows):
                v = _fval(r)
                if v is not None:
                    core_vals.append(v)
                    metrics.append(_m(now, device_id, "cpu_load", v, {"core": str(i)}))

            if not cpu_found and core_vals:
                metrics.append(_m(now, device_id, "cpu_utilization", sum(core_vals) / len(core_vals)))
                cpu_found = True

            if not cpu_found:
                user = await _snmp_get(snmp, "1.3.6.1.4.1.2021.11.9.0")
                system = await _snmp_get(snmp, "1.3.6.1.4.1.2021.11.10.0")
                if user is not None and system is not None:
                    metrics.append(_m(now, device_id, "cpu_utilization", user + system))

            # ── Aggregate memory (UCD with buffers/cache correction) ──
            mem_found = False
            for total_oid, free_oid, buf_oid, cache_oid in MEM_OIDS_UCD:
                total = await _snmp_get(snmp, total_oid)
                free = await _snmp_get(snmp, free_oid)
                if total is not None and free is not None and total > 0:
                    buffers = await _snmp_get(snmp, buf_oid) or 0
                    cached = await _snmp_get(snmp, cache_oid) or 0
                    used = total - free - buffers - cached
                    metrics.append(_m(now, device_id, "memory_utilization", max((used / total) * 100.0, 0)))
                    mem_found = True
                    break

            # ── hrStorageTable walk — RAM + Disk partitions ──
            st_descr = await _snmp_walk(snmp, "1.3.6.1.2.1.25.2.3.1.3")
            st_units = await _snmp_walk(snmp, "1.3.6.1.2.1.25.2.3.1.4")
            st_size = await _snmp_walk(snmp, "1.3.6.1.2.1.25.2.3.1.5")
            st_used = await _snmp_walk(snmp, "1.3.6.1.2.1.25.2.3.1.6")

            for d, u, s, us in zip(st_descr, st_units, st_size, st_used):
                descr = _val(d) or ""
                unit = _fval(u) or 1
                total_b = (_fval(s) or 0) * unit
                used_b = (_fval(us) or 0) * unit
                if total_b <= 0:
                    continue
                pct = (used_b / total_b) * 100.0
                dl = descr.lower()
                if "mem" in dl or "ram" in dl or "physical" in dl:
                    stype = "ram"
                elif descr.startswith("/") or "disk" in dl or ":" in descr:
                    stype = "disk"
                else:
                    continue
                label = {"mount": descr, "type": stype}
                metrics.append(_m(now, device_id, "storage_used_pct", pct, label))
                metrics.append(_m(now, device_id, "storage_total_bytes", total_b, label))
                metrics.append(_m(now, device_id, "storage_used_bytes", used_b, label))
                if stype == "ram" and not mem_found:
                    metrics.append(_m(now, device_id, "memory_utilization", pct))
                    mem_found = True

            # ── Interface metrics ──
            #
            # Keyed by ifIndex read off each row's OID, not by position in
            # the walk. These tables are sparse and the optional columns are
            # patchily implemented, so zipping by position pairs one
            # interface's name with another's counters the moment two walks
            # come back different lengths -- which, on the Windows host that
            # answers ifDescr for 63 interfaces and ifName with one null
            # row, is every single cycle.
            if_descr = _by_index(await _snmp_walk(snmp, IF_DESCR_OID))
            if_name = _by_index(await _snmp_walk_under(snmp, IF_NAME_OID))
            if_status = _by_index(await _snmp_walk(snmp, IF_OPER_STATUS_OID))
            if_err_in = _by_index(await _snmp_walk(snmp, IF_ERR_IN_OID))
            if_err_out = _by_index(await _snmp_walk(snmp, IF_ERR_OUT_OID))
            if_speed = _by_index(await _snmp_walk(snmp, IF_SPEED_OID))
            if_hi_speed = _by_index(await _snmp_walk_under(snmp, IF_HIGH_SPEED_OID))
            if_hc_in = _by_index(await _snmp_walk_under(snmp, IF_HC_IN_OID))
            if_hc_out = _by_index(await _snmp_walk_under(snmp, IF_HC_OUT_OID))
            if_in = _by_index(await _snmp_walk(snmp, IF_IN_OID))
            if_out = _by_index(await _snmp_walk(snmp, IF_OUT_OID))

            for idx in sorted(set(if_descr) | set(if_name),
                              key=lambda s: int(s) if s.isdigit() else 0):
                # ifDescr first: it is what every interface in this estate
                # has been labelled with since the first poll, and leading
                # with ifName would rename them all and orphan the history.
                # ifName is the fallback for agents that leave ifDescr empty.
                iface = (_val(if_descr.get(idx)) or _val(if_name.get(idx))
                         or f"if{idx}")
                lbl = {"interface": iface}

                for name, row in (
                    ("if_oper_status", if_status.get(idx)),
                    ("if_err_in", if_err_in.get(idx)),
                    ("if_err_out", if_err_out.get(idx)),
                    # 64-bit where the agent has it, 32-bit where it does not.
                    ("if_in_bytes", if_hc_in.get(idx) or if_in.get(idx)),
                    ("if_out_bytes", if_hc_out.get(idx) or if_out.get(idx)),
                ):
                    v = _fval(row) if row is not None else None
                    if v is not None:
                        metrics.append(_m(now, device_id, name, v, lbl))

                # Link capacity, so a throughput figure can be read against
                # the line rate instead of as a bare number. ifHighSpeed is
                # Mbit/s; ifSpeed is bit/s and reads 4294967295 on anything
                # it cannot represent, which is not a speed but a ceiling.
                hi = _fval(if_hi_speed.get(idx)) if idx in if_hi_speed else None
                lo = _fval(if_speed.get(idx)) if idx in if_speed else None
                speed = (hi * 1_000_000) if hi else (lo if lo and lo < 4294967295 else None)
                if speed:
                    metrics.append(_m(now, device_id, "if_speed_bps", speed, lbl))

            # ── Process table (top 20 by memory) ──
            #
            # Four walks over every running process, and by far the most
            # expensive thing here, so it is sampled every
            # PROCESS_EVERY_N_CYCLES rather than every cycle. GETBULK is what
            # makes it finish at all: a server with 1481 processes answers a
            # column in ~3s over GETBULK and never finished one over GETNEXT.
            if with_processes:
                # Joined on hrSWRunIndex, not zipped by position. These are
                # four separate walks -- and hrSWRunPerf is a different table
                # from hrSWRun -- so a process that exits between two of them
                # shifts every later row and silently reattributes memory and
                # CPU to the wrong process. The same assumption was already
                # wrong for the interface columns.
                proc_names = _by_index(await _snmp_bulk_walk_under(snmp, HR_SW_RUN_NAME_OID))
                proc_status = _by_index(await _snmp_bulk_walk_under(snmp, HR_SW_RUN_STATUS_OID))
                proc_mem = _by_index(await _snmp_bulk_walk_under(snmp, HR_SW_PERF_MEM_OID))
                proc_cpu = _by_index(await _snmp_bulk_walk_under(snmp, HR_SW_PERF_CPU_OID))

                procs = []
                for pid, row in proc_names.items():
                    name = (_val(row) or "").strip()
                    if not name:
                        continue
                    procs.append({
                        "name": name,
                        "pid": pid,
                        "mem": (_fval(proc_mem[pid]) if pid in proc_mem else 0) or 0,
                        "cpu_time": (_fval(proc_cpu[pid]) if pid in proc_cpu else 0) or 0,
                        "status": (_fval(proc_status[pid]) if pid in proc_status else 0) or 0,
                    })

                for p in sorted(procs, key=lambda x: x["mem"], reverse=True)[:20]:
                    lbl = {"process": p["name"], "pid": p["pid"]}
                    metrics.append(_m(now, device_id, "proc_mem_kb", p["mem"], lbl))
                    metrics.append(_m(now, device_id, "proc_cpu_time", p["cpu_time"], lbl))
                    metrics.append(_m(now, device_id, "proc_status", p["status"], lbl))

                # ── Installed software (hrSWInstalled) ──
                #
                # Walked here rather than only by a discovery scan. The scan
                # was the one place that collected it, so a device whose SNMP
                # was switched on after the last sweep -- the normal case for
                # a newly added server -- had an empty Software tab for good,
                # with nothing on the page to say that was why.
                software = []
                for r in await _snmp_bulk_walk_under(snmp, HR_SW_INSTALLED_OID):
                    val = (_val(r) or "").strip()
                    if val:
                        software.append(val[:500])
                if software:
                    extras["software"] = software

            # ── Model, where the agent states one outright ──
            # entPhysicalModelName is columnar; the chassis is normally row 1
            # but the first non-empty value is taken rather than assuming so.
            for r in await _snmp_walk_under(snmp, ENT_MODEL_OID):
                val = _val(r)
                if val and val.strip():
                    extras["identity"]["model"] = val.strip()
                    break

            # ── Vendor MIBs ──
            # A FortiGate reports nothing useful through the standard MIBs, so
            # without this branch it yields interfaces and no CPU, memory,
            # model or vendor at all.
            if await _snmp_walk_under(snmp, PRINTER_MIB_OID):
                extras["is_printer"] = True
                try:
                    pr_metrics, pr_attrs, _ = await printer.poll(
                        snmp, _snmp_str, _snmp_get, _snmp_walk_pairs
                    )
                    for name, value, labels in pr_metrics:
                        metrics.append(_m(now, device_id, name, value, labels))
                    extras["attributes"].update(pr_attrs)
                except Exception as e:
                    log.warning(f"  Printer poll failed for {ip}: {e!r}")

            if fortinet.is_fortinet(extras["sys_object_id"]):
                try:
                    fg_metrics, fg_attrs, fg_ident = await fortinet.poll(
                        snmp, _snmp_str, _snmp_get, _snmp_walk_pairs
                    )
                    for name, value, labels in fg_metrics:
                        metrics.append(_m(now, device_id, name, value, labels))
                    extras["attributes"].update(fg_attrs)
                    # A model resolved from sysObjectID is the marketing name
                    # ("FortiGate 60F"); entPhysicalModelName gives the
                    # internal one ("FGT_60F"). The former reads better.
                    fg_model = fortinet.model_from_sys_object_id(extras["sys_object_id"])
                    if fg_model:
                        fg_ident["model"] = fg_model
                    extras["identity"].update({k: v for k, v in fg_ident.items() if v})
                except Exception as e:
                    log.warning(f"  Fortinet poll failed for {ip}: {e!r}")

            # ── Uptime ──
            # Host uptime first, agent uptime only if the device has no
            # Host Resources. A zero is treated as no answer: some agents
            # return 0 for an OID they carry but do not populate, and 0
            # would otherwise beat a perfectly good sysUpTime.
            uptime = await _snmp_get(snmp, HR_SYSTEM_UPTIME_OID)
            if not uptime:
                uptime = await _snmp_get(snmp, UPTIME_OID)
            if uptime is not None:
                metrics.append(_m(now, device_id, "uptime", uptime))
    except Exception as e:
        log.debug(f"Poll error for {ip}: {e}")

    return metrics, extras


# ── Alert evaluation ──

OPERATORS = {
    ">": lambda v, t: v > t,
    ">=": lambda v, t: v >= t,
    "<": lambda v, t: v < t,
    "<=": lambda v, t: v <= t,
    "=": lambda v, t: v == t,
}


async def evaluate_alerts(metrics: list[dict], device_map: dict, redis_client: aioredis.Redis):
    if not metrics:
        return

    async with AsyncSessionLocal() as session:
        result = await session.execute(select(AlertRule).where(AlertRule.metric_name != "syslog_severity"))
        rules = result.scalars().all()

    if not rules:
        return

    latest: dict[tuple[int, str], float] = {}
    for m in metrics:
        if not m.get("labels"):
            key = (m["device_id"], m["metric_name"])
            latest[key] = m["metric_value"]

    now = datetime.now(timezone.utc)

    async with AsyncSessionLocal() as session:
        for rule in rules:
            op_fn = OPERATORS.get(rule.operator)
            if not op_fn:
                continue
            for (dev_id, metric_name), value in latest.items():
                if metric_name != rule.metric_name:
                    continue
                violated = op_fn(value, rule.threshold)
                existing = await session.execute(
                    select(ActiveAlert).where(
                        ActiveAlert.device_id == dev_id,
                        ActiveAlert.alert_rule_id == rule.id,
                        ActiveAlert.resolved_at.is_(None),
                    )
                )
                open_alerts = existing.scalars().all()
                if len(open_alerts) > 1:
                    log.warning(
                        f"  {len(open_alerts)} duplicate open alerts found for device={dev_id} "
                        f"rule={rule.id} -- using the most recent, leaving the rest as-is"
                    )
                alert = max(open_alerts, key=lambda a: a.triggered_at) if open_alerts else None
                if violated and not alert:
                    dev, _ = device_map.get(dev_id, (None, ""))
                    ip = dev.ip_address if dev else "unknown"
                    new_alert = ActiveAlert(
                        device_id=dev_id, alert_rule_id=rule.id,
                        message=f"{metric_name} {rule.operator} {rule.threshold} (current: {value:.1f}) on {ip}",
                        severity=rule.severity, triggered_at=now,
                    )
                    session.add(new_alert)
                    await session.flush()
                    log.warning(f"  ALERT [{rule.severity}] {new_alert.message}")
                    try:
                        await redis_client.publish("nms_realtime", json.dumps({
                            "type": "alert", "alert_id": new_alert.id, "device_id": dev_id,
                            "ip_address": ip, "severity": rule.severity,
                            "message": new_alert.message, "triggered_at": now.isoformat(), "source": "poller",
                        }))
                    except Exception:
                        pass
                elif not violated and alert:
                    alert.resolved_at = now
                    log.info(f"  RESOLVED alert #{alert.id} for device {dev_id}")
        await session.commit()


# ── Main poll cycle ──

async def run_poll_cycle(redis_client: aioredis.Redis):
    global _cycle_number
    cycle_start = time.monotonic()
    _cycle_number += 1
    want_processes = (_cycle_number % PROCESS_EVERY_N_CYCLES) == 1

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(Device, Credential)
            .join(device_credentials, Device.id == device_credentials.c.device_id, isouter=True)
            .join(Credential, Credential.id == device_credentials.c.credential_id, isouter=True)
            .where(Credential.type.in_(["snmp_v2c", "snmp_v3"]) | (Credential.id.is_(None)))
        )
        rows = result.all()

    device_map: dict[int, tuple[Device, str]] = {}
    for dev, cred in rows:
        if dev.id not in device_map and cred and cred.community_string:
            try:
                plain = decrypt_value(cred.community_string)
            except Exception:
                plain = cred.community_string
            device_map[dev.id] = (dev, plain)

    if not device_map:
        async with AsyncSessionLocal() as session:
            result = await session.execute(select(Device))
            for dev in result.scalars().all():
                device_map[dev.id] = (dev, "public")

    if not device_map:
        log.info("No devices to poll")
        return

    log.info(f"Polling {len(device_map)} devices...")

    # Phase 1 -- reachability. Cheap, and it decides who is worth an SNMP walk.
    ping_sem = asyncio.Semaphore(PING_CONCURRENCY)

    async def ping_one(ip: str) -> bool:
        async with ping_sem:
            return await ping_host(ip)

    dev_ids = list(device_map)
    ping_results = dict(zip(
        dev_ids,
        await asyncio.gather(*[ping_one(device_map[d][0].ip_address) for d in dev_ids]),
    ))

    # Phase 2 -- SNMP, only for hosts that could plausibly answer.
    #
    # Previously every device got a full walk whatever its state. Each
    # unreachable host then sat through ~15 walks x 4s x 2 attempts before
    # giving up, and with half this inventory down that dead weight was most
    # of the cycle: 178s against a 30s interval. Worse, those stalled sockets
    # crowded out the devices that *were* answering.
    #
    # A host that blocks ICMP but speaks SNMP still gets polled, via the
    # snmp_status == "on" arm, so this narrows wasted work rather than
    # coverage.
    def worth_polling(dev_id: int) -> bool:
        dev, _ = device_map[dev_id]
        return ping_results.get(dev_id, False) or dev.snmp_status == "on"

    poll_ids = [d for d in dev_ids if worth_polling(d)]
    skipped = len(dev_ids) - len(poll_ids)

    log.info(
        f"  Reachability: {sum(ping_results.values())} responded to ping; "
        f"SNMP attempted on {len(poll_ids)}, skipped {skipped} unreachable"
        + ("; process tables included this cycle" if want_processes else "")
    )

    snmp_sem = asyncio.Semaphore(SNMP_CONCURRENCY)

    async def poll_one(dev_id: int) -> tuple[list[dict], dict]:
        dev, community = device_map[dev_id]
        async with snmp_sem:
            return await poll_device(
                dev.ip_address, community, dev_id, with_processes=want_processes
            )

    results = dict(zip(poll_ids, await asyncio.gather(*[poll_one(d) for d in poll_ids])))
    polled = {k: v[0] for k, v in results.items()}
    extras_by_device = {k: v[1] for k, v in results.items()}

    all_metrics: list[dict] = []
    status_updates: list[dict] = []

    for dev_id, (dev, community) in device_map.items():
        metrics = polled.get(dev_id, [])
        alive = ping_results.get(dev_id, False)
        snmp_ok = len(metrics) > 0

        if snmp_ok:
            all_metrics.extend(metrics)
            _fail_counts[dev_id] = 0

        # Status = ping-based (device reachability)
        if alive:
            device_status = "up"
        else:
            _fail_counts[dev_id] = _fail_counts.get(dev_id, 0) + 1
            device_status = "down" if _fail_counts[dev_id] >= FAIL_THRESHOLD else dev.status

        # SNMP status = separate indicator
        snmp_status = "on" if snmp_ok else "off"

        status_updates.append({
            "device_id": dev_id, "status": device_status,
            "snmp_status": snmp_status, "metrics": metrics,
            "extras": extras_by_device.get(dev_id) or {},
        })

    if all_metrics:
        stored = 0
        from collections import defaultdict
        by_device: dict = defaultdict(list)
        for m in all_metrics:
            by_device[m["device_id"]].append(m)
        # Each device gets its own session so one failure doesn't affect others
        for dev_id, dev_metrics in by_device.items():
            # Deep-sanitize all label strings right before insert
            clean = []
            for m in dev_metrics:
                lbl = {k: (v.replace(chr(0), "") if isinstance(v, str) else v)
                       for k, v in m["labels"].items()}
                clean.append({**m, "labels": lbl})
            async with AsyncSessionLocal() as session:
                try:
                    await session.execute(insert(Metric), clean)
                    await session.commit()
                    stored += len(clean)
                except Exception as e:
                    log.warning(f"  Metrics insert failed for device {dev_id}: {e!r}")
        log.info(f"  Stored {stored} metric samples")

    # Update device statuses + auto-fingerprint devices missing metadata
    async with AsyncSessionLocal() as session:
        for update in status_updates:
            dev_result = await session.execute(select(Device).where(Device.id == update["device_id"]))
            dev = dev_result.scalar_one_or_none()
            if not dev:
                continue
            changed = False
            if dev.status != update["status"]:
                # Recorded before the field is overwritten: `dev.status` is
                # the only place the previous state exists at this point.
                previous = dev.status
                now = datetime.now(timezone.utc)
                duration = (
                    (now - dev.state_since).total_seconds()
                    if dev.state_since else None
                )
                session.add(DeviceStateChange(
                    device_id=dev.id,
                    state=update["status"],
                    previous_state=previous,
                    changed_at=now,
                    previous_duration_seconds=duration,
                    # Reachability is decided by ping for every device; SNMP
                    # answering is tracked separately as snmp_status.
                    source="ping",
                ))
                dev.state_since = now
                dev.status = update["status"]
                changed = True
                log.info(f"  Device {dev.ip_address} status -> {update['status']}")
            elif dev.state_since is None:
                # First sight of a device that has never changed state: the
                # current state has to start somewhere, and without this the
                # whole estate reports "duration unknown" forever.
                now = datetime.now(timezone.utc)
                session.add(DeviceStateChange(
                    device_id=dev.id, state=dev.status, previous_state=None,
                    changed_at=now, previous_duration_seconds=None, source="ping",
                ))
                dev.state_since = now
                changed = True
            if dev.snmp_status != update["snmp_status"]:
                dev.snmp_status = update["snmp_status"]
                changed = True
                log.info(f"  Device {dev.ip_address} snmp -> {update['snmp_status']}")
            if changed:
                dev.updated_at = datetime.now(timezone.utc)

            fp_changed = False
            # Auto-fingerprint. Runs whenever the device answered SNMP this
            # cycle, not just when a field is empty: a TTL guess written before
            # SNMP was enabled leaves os_info non-empty, and the old
            # "only if missing" gate then meant the real sysDescr was never
            # read again for the life of the device.
            if update["snmp_status"] == "on":
                _, community = device_map.get(update["device_id"], (None, "public"))
                extras = update.get("extras") or {}
                try:
                    async with aiosnmp.Snmp(host=dev.ip_address, community=community, port=161, timeout=3, retries=1) as snmp:
                        # sysName / sysLocation only fill blanks — an operator may
                        # have named the device deliberately, and that beats sysName.
                        #
                        # "Blank" has to mean whitespace-only, not just empty:
                        # an agent that has never had sysLocation configured
                        # commonly answers with a single space, and a stored
                        # " " is both un-fillable and invisible on screen.
                        for oid, attr in [(SYS_NAME_OID, "hostname"), (SYS_LOCATION_OID, "location")]:
                            current = getattr(dev, attr)
                            if current is not None and not current.strip():
                                setattr(dev, attr, None)
                                current = None
                                fp_changed = True
                            if not current:
                                val = await _snmp_str(snmp, oid)
                                if val:
                                    setattr(dev, attr, val[:255])
                                    fp_changed = True

                        descr = await _snmp_str(snmp, SYS_DESCR_OID)
                        if descr:
                            vendor, model = parse_sys_descr(descr)
                            if vendor and not dev.vendor:
                                dev.vendor = vendor[:100]
                                fp_changed = True
                            if model and not dev.model:
                                dev.model = model[:100]
                                fp_changed = True
                            # os_info is the one field SNMP always overwrites.
                            # Unlike hostname/vendor/model it is not part of the
                            # device create/update schema, so it is purely derived
                            # and there is no operator edit to preserve — while a
                            # stale TTL guess or an older parse of the same
                            # sysDescr is exactly what needs replacing.
                            os_val = parse_os_info(descr)
                            if os_val and os_val != dev.os_info:
                                dev.os_info = os_val[:255]
                                fp_changed = True

                        # sysObjectID names the vendor's enterprise arc, which is
                        # the only clue on agents whose sysDescr omits the make --
                        # a FortiGate's sysDescr is whatever the operator typed.
                        sys_oid = extras.get("sys_object_id") or await _snmp_str(snmp, SYS_OBJECT_ID_OID)
                        if not dev.vendor:
                            vendor = _vendor_from_sys_object_id(sys_oid)
                            if vendor:
                                dev.vendor = vendor
                                fp_changed = True

                        # Anything the agent stated outright beats anything
                        # parsed out of sysDescr's free text, so it is applied
                        # after the sysDescr pass rather than before.
                        ident = extras.get("identity") or {}
                        if ident.get("model") and ident["model"] != dev.model:
                            dev.model = ident["model"][:100]
                            fp_changed = True
                        if ident.get("os_info") and ident["os_info"] != dev.os_info:
                            dev.os_info = ident["os_info"][:255]
                            fp_changed = True

                        # Printers: the model lives in hrDeviceDescr, and the
                        # Printer MIB answering is what proves it is one.
                        # poll_device already walked the Printer MIB to
                        # collect consumables, so its answer is reused here
                        # rather than walking it a second time.
                        is_printer = bool(extras.get("is_printer")) or dev.device_type == "printer"
                        if is_printer and not dev.model:
                            for r in await _snmp_walk_under(snmp, HR_DEVICE_DESCR_OID):
                                val = _val(r)
                                if val and val.strip():
                                    dev.model = val.strip()[:100]
                                    fp_changed = True
                                    break

                        # NULL device_type means "nobody has classified this
                        # yet", so filling it in is not overwriting a choice.
                        # An explicit "other" is a choice and is left alone.
                        if dev.device_type is None:
                            services = await _snmp_get(snmp, "1.3.6.1.2.1.1.7.0")
                            guess = infer_device_type(
                                dev.vendor, dev.os_info, descr, sys_oid,
                                int(services) if services is not None else None,
                                is_printer,
                            )
                            if guess:
                                dev.device_type = guess
                                fp_changed = True

                        # Vendor facts replace rather than merge: a key that
                        # has stopped being reported should disappear, not
                        # linger as a stale reading.
                        attrs = extras.get("attributes") or {}
                        if attrs and attrs != (dev.attributes or {}):
                            dev.attributes = attrs
                            fp_changed = True
                except Exception as e:
                    # Previously a bare pass, so a fingerprint that failed every
                    # cycle looked identical to one that was never attempted.
                    log.debug(f"  Fingerprint failed for {dev.ip_address}: {e!r}")

            # TTL fallback only for devices with no SNMP answer at all; this is a
            # guess and is marked as such so SNMP can overwrite it later.
            elif update["status"] == "up" and not dev.os_info:
                try:
                    _, ttl = await ping_host(dev.ip_address)
                    if ttl is not None:
                        guess = guess_os_from_ttl(ttl)
                        if guess:
                            dev.os_info = guess
                            fp_changed = True
                except Exception:
                    pass

            # Installed software, on the cycles that collected it. Additive
            # on purpose: a walk that times out comes back empty, and an
            # empty walk must not be allowed to read as "every package was
            # uninstalled". Removals are therefore not tracked here.
            sw_names = (update.get("extras") or {}).get("software") or []
            if sw_names:
                known_result = await session.execute(
                    select(InstalledSoftware.software_name)
                    .where(InstalledSoftware.device_id == dev.id)
                )
                known = {row[0] for row in known_result}
                discovered_at = datetime.now(timezone.utc)
                added = 0
                for name in sw_names:
                    if name in known:
                        continue
                    known.add(name)
                    session.add(InstalledSoftware(
                        device_id=dev.id, software_name=name,
                        discovered_at=discovered_at,
                    ))
                    added += 1
                if added:
                    log.info(f"  {dev.ip_address}: +{added} installed packages")

            if fp_changed:
                dev.updated_at = datetime.now(timezone.utc)
                log.info(f"  Updated {dev.ip_address}: hostname={dev.hostname} vendor={dev.vendor} model={dev.model} os={dev.os_info}")
        await session.commit()

    try:
        await evaluate_alerts(all_metrics, device_map, redis_client)
    except Exception as e:
        log.error(f"  Alert evaluation error: {e}")

    for update in status_updates:
        dev_id = update["device_id"]
        dev, _ = device_map[dev_id]
        agg = {m["metric_name"]: m["metric_value"] for m in update["metrics"] if not m.get("labels")}
        payload = {
            "type": "poll_result", "device_id": dev_id, "ip_address": dev.ip_address,
            "hostname": dev.hostname, "status": update["status"],
            "timestamp": datetime.now(timezone.utc).isoformat(), "metrics": agg,
        }
        try:
            await redis_client.publish("nms_realtime", json.dumps(payload))
        except Exception as e:
            log.warning(f"  Redis publish failed: {e}")

    await touch_observation_window()

    elapsed = time.monotonic() - cycle_start
    up = sum(1 for u in status_updates if u["status"] == "up")
    down = sum(1 for u in status_updates if u["status"] == "down")
    log.info(f"  Cycle complete in {elapsed:.1f}s -- {up} up, {down} down, {len(all_metrics)} metrics")


METRICS_RETENTION_DAYS = int(os.environ.get("METRICS_RETENTION_DAYS", "7"))
RETENTION_BATCH_ROWS = 50_000
# A single pass has to be bounded: the first run after this function started
# working again has months of backlog to clear, and holding the poll loop for
# all of it would stall monitoring. Whatever is left is picked up next pass.
RETENTION_MAX_BATCHES_PER_PASS = 40
_cleanup_counter = 0


async def _run_retention_cleanup():
    """Delete metrics older than METRICS_RETENTION_DAYS, in bounded batches.

    PostgreSQL has no LIMIT on DELETE, and SQLAlchemy's Delete has no
    .limit() -- the previous form raised AttributeError on every call, inside
    a try/except that logged it as a warning. It never deleted a row, so the
    7-day policy was never enforced and the table grew without bound.

    Batching goes through a subquery against the primary key instead, which
    keeps each transaction short enough not to block the poller's inserts.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=METRICS_RETENTION_DAYS)
    total_deleted = 0

    for _ in range(RETENTION_MAX_BATCHES_PER_PASS):
        async with AsyncSessionLocal() as session:
            doomed = (
                select(
                    Metric.timestamp, Metric.device_id,
                    Metric.metric_name, Metric.label_hash,
                )
                .where(Metric.timestamp < cutoff)
                .limit(RETENTION_BATCH_ROWS)
                .subquery()
            )
            result = await session.execute(
                delete(Metric).where(
                    tuple_(
                        Metric.timestamp, Metric.device_id,
                        Metric.metric_name, Metric.label_hash,
                    ).in_(select(doomed))
                )
            )
            await session.commit()

        deleted = result.rowcount or 0
        total_deleted += deleted
        if deleted < RETENTION_BATCH_ROWS:
            break
        await asyncio.sleep(0.1)  # yield between batches

    if total_deleted:
        log.info(
            f"  Retention cleanup: deleted {total_deleted} metrics older than "
            f"{METRICS_RETENTION_DAYS} days (cutoff {cutoff.isoformat()})"
        )


async def main(interval: int):
    global _cleanup_counter
    acquire_singleton_lock()
    log.info(f"Poller starting (interval={interval}s, retention={METRICS_RETENTION_DAYS}d)")
    await open_observation_window()
    redis_client = aioredis.from_url(settings.REDIS_URL)
    try:
        await redis_client.ping()
        log.info("Redis connected")
    except Exception as e:
        log.warning(f"Redis unavailable ({e})")

    while True:
        try:
            await run_poll_cycle(redis_client)
        except Exception as e:
            log.error(f"Poll cycle error: {e}")

        # Run retention cleanup every 20 cycles (~10 minutes at 30s interval)
        _cleanup_counter += 1
        if _cleanup_counter % 20 == 0:
            try:
                await _run_retention_cleanup()
            except Exception as e:
                log.warning(f"Retention cleanup failed: {e}")

        await asyncio.sleep(interval)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NMS SNMP Poller")
    parser.add_argument("--interval", type=int, default=settings.POLL_INTERVAL_SECONDS)
    args = parser.parse_args()
    asyncio.run(main(args.interval))

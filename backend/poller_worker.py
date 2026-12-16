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
from app.core.metric_purge import purge_orphan_metrics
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


from app.collection.snmp_helpers import *  # noqa: F401,F403  (moved there; see that module)
from app.collection.snmp_helpers import (  # noqa: F401  underscore names are not exported by *
    _ENTERPRISE_VENDORS, _NETWORK_VENDORS, _PRINTER_VENDORS, _by_index, _fval, _m,
    _rows_under, _sanitize, _snmp_bulk_walk, _snmp_bulk_walk_under, _snmp_get,
    _snmp_str, _snmp_walk, _snmp_walk_pairs, _snmp_walk_under, _val,
    _vendor_from_sys_object_id,
)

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
    """The legacy alert rules (ALARM_ENGINE=legacy), raised through K1.

    Same behaviour as before 2.0: device-level series only, one alarm per
    (device, rule), raised at the first breach and cleared at the first
    non-breach. Only the transitions are reported, so `count` stays 1.
    """
    from app.alarms.contract import AlarmEvent, Severity, clear_alarm, raise_alarm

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
        open_keys = set((await session.execute(
            select(ActiveAlert.dedup_key).where(ActiveAlert.source == "rule",
                                                ActiveAlert.resolved_at.is_(None))
        )).scalars().all())

    for rule in rules:
        op_fn = OPERATORS.get(rule.operator)
        if not op_fn:
            continue
        for (dev_id, metric_name), value in latest.items():
            if metric_name != rule.metric_name:
                continue
            violated = op_fn(value, rule.threshold)
            dev, _ = device_map.get(dev_id, (None, ""))
            ip = dev.ip_address if dev else "unknown"
            event = AlarmEvent(
                source="rule", device_id=dev_id, severity=Severity.parse(rule.severity, Severity.WARNING),
                message=f"{metric_name} {rule.operator} {rule.threshold} (current: {value:.1f}) on {ip}",
                at=now, rule_ref=f"alert_rule:{rule.id}", metric_name=metric_name, value=value,
            )
            if violated and event.dedup_key not in open_keys:
                await raise_alarm(event, redis=redis_client)
            elif not violated and event.dedup_key in open_keys:
                await clear_alarm(event.dedup_key, now, redis=redis_client)
                log.info(f"  RESOLVED {event.dedup_key}")


# Which alarm engine evaluates poll results. "v2" is the threshold engine
# (app/alarms/threshold_eval.py): profiles, per-object bindings,
# hysteresis. "legacy" is evaluate_alerts() above over the old alert_rules,
# kept so a deployment can fall back by changing one environment variable.
# Under v2 the alert_rules rows have been migrated and are never evaluated,
# so nothing is raised twice.
ALARM_ENGINE = os.environ.get("ALARM_ENGINE", "v2").strip().lower()
_evaluator = None


def alarm_evaluator():
    global _evaluator
    if ALARM_ENGINE == "legacy":
        return evaluate_alerts
    if _evaluator is None:
        from app.alarms.threshold_eval import ThresholdEvaluator
        _evaluator = ThresholdEvaluator()
    return _evaluator


async def sweep_alarms(redis_client) -> None:
    """Promote held raises, finish held clears, end quiet floods, release
    correlated alarms whose parent is back (Task 2.1)."""
    from app.alarms.pipeline import get_pipeline
    stats = await get_pipeline().sweep(redis_client)
    if any(stats.values()):
        log.info(f"  Alarm sweep: {stats}")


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
        # Interface up/down history for link SLAs (Task 3.3).
        try:
            await _LEGACY_IFACE_TRACKER.observe(all_metrics)
        except Exception as e:
            log.warning(f"  Interface state tracking failed: {e!r}")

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
                        # ...except the custom-field namespace (Task 6.1).
                        from app.core.custom_fields import merge_vendor_attrs
                        attrs = extras.get("attributes") or {}
                        merged = merge_vendor_attrs(dev.attributes, attrs)
                        if attrs and merged != (dev.attributes or {}):
                            dev.attributes = merged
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
        await alarm_evaluator()(all_metrics, device_map, redis_client)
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


async def _run_orphan_metric_sweep():
    """Remove samples of deleted devices that the API's purge did not finish.

    The API purges a device's history right after deleting it; this catches
    a purge cut short by a restart, and samples written by a poll cycle that
    was already running when its device was deleted. Bounded like retention,
    so it never stalls polling; whatever is left goes next pass.
    """
    deleted = await purge_orphan_metrics(max_batches=RETENTION_MAX_BATCHES_PER_PASS)
    if deleted:
        log.info(f"  Removed {deleted} metric samples of deleted devices")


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

    if SCHEDULER_MODE == "v2":
        await _run_scheduler(redis_client, interval)
        return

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
            try:
                await _run_orphan_metric_sweep()
            except Exception as e:
                log.warning(f"Orphan metric sweep failed: {e}")

        await asyncio.sleep(interval)


# Which loop runs. "v2" is the per-object scheduler (app/collection), which
# polls each component of each device on its own interval and honours
# polling policies and profiles. "legacy" is the loop above, kept unchanged
# so a deployment can fall back by changing one environment variable.
SCHEDULER_MODE = os.environ.get("POLLER_SCHEDULER", "v2").strip().lower()
HEARTBEAT_SECONDS = 30
HOUSEKEEPING_SECONDS = 600
REMOTE_DRAIN_SECONDS = 2
POLICY_SWEEP_SECONDS = 3600
ALARM_SWEEP_SECONDS = 5
LINK_CHECK_SECONDS = 30

from app.sla.interface_state import InterfaceStateTracker  # noqa: E402

_LEGACY_IFACE_TRACKER = InterfaceStateTracker()
MAINTENANCE_TOPUP_SECONDS = 3600


async def check_link_groups(redis_client) -> None:
    from app.sla.links import reconcile_all_down
    try:
        await reconcile_all_down(redis_client)
    except Exception as e:
        log.error(f"Link group check failed: {e!r}")


async def top_up_maintenance() -> None:
    from app.maintenance import service as maint
    try:
        async with AsyncSessionLocal() as session:
            added = await maint.top_up(session)
            await session.commit()
        if added:
            await maint.changed()
            log.info(f"Maintenance: {added} occurrence(s) added to the calendar")
    except Exception as e:
        log.error(f"Maintenance top-up failed: {e!r}")


async def _run_scheduler(redis_client, interval: int) -> None:
    # The --interval argument means what it always did: the built-in
    # default for everything without a policy of its own.
    os.environ["POLL_INTERVAL_SECONDS"] = str(interval)
    import app.collection.core  # noqa: F401  registers the collectors
    from app.collection.scheduler import Scheduler, sweep_orphan_policies

    from app.pollers import ingest as remote_ingest
    from app.pollers.health import CHECK_SECONDS, Watcher

    log.info("Using the per-object polling scheduler (POLLER_SCHEDULER=v2)")
    log.info(f"Alarm engine: {ALARM_ENGINE}")
    # Phase 10: devices owned by a remote poller or OT edge are left out of
    # the central plan (unless their poller has failed over to central), and
    # their results arrive through the collect_batches inbox instead.
    watcher = Watcher()

    async def drain_remote() -> None:
        while await remote_ingest.drain(scheduler):
            pass

    scheduler = Scheduler(
        redis_client,
        alert_evaluator=alarm_evaluator(),
        availability_alarms=True,
        loader=watcher.load_snapshot,
        housekeeping=[
            (REMOTE_DRAIN_SECONDS, drain_remote),
            (CHECK_SECONDS, watcher.check),
            (HOUSEKEEPING_SECONDS, remote_ingest.prune),
            (ALARM_SWEEP_SECONDS, lambda: sweep_alarms(redis_client)),
            # The observation window is extended on a timer of its own now:
            # with jobs on different intervals there is no "cycle" left to
            # hang it on, and availability treats a run silent for
            # STALE_RUN_SECONDS (180) as stopped.
            (HEARTBEAT_SECONDS, touch_observation_window),
            # Raw retention belongs to rollup_worker.py now: it drops whole
            # day partitions, and never before the 5-minute tier has
            # summarised them. Deleting here too would race it.
            (HOUSEKEEPING_SECONDS, _run_orphan_metric_sweep),
            (POLICY_SWEEP_SECONDS, sweep_orphan_policies),
            # "All links down" for primary/secondary link groups (Task 3.3).
            (LINK_CHECK_SECONDS, lambda: check_link_groups(redis_client)),
            # Maintenance occurrences coming inside the horizon (Task 3.1).
            (MAINTENANCE_TOPUP_SECONDS, top_up_maintenance),
        ],
    )
    watcher.scheduler = scheduler
    await scheduler.run()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NMS SNMP Poller")
    parser.add_argument("--interval", type=int, default=settings.POLL_INTERVAL_SECONDS)
    args = parser.parse_args()
    asyncio.run(main(args.interval))

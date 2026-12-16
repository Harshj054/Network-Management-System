"""CPU, memory and uptime: the device-level series the alert rules read.

Also the component that decides `snmp_status`: if this job is answered, the
device speaks SNMP.
"""
from __future__ import annotations

from app.collection.contract import CollectContext, CollectResult, SYSTEM, register
from app.collection.core.base import BaseCollector, snmp_session
from app.collection.snmp_helpers import (
    CPU_OIDS, HR_SYSTEM_UPTIME_OID, MEM_OIDS_UCD, SYS_OBJECT_ID_OID, UPTIME_OID,
    _fval, _m, _snmp_get, _snmp_str, _snmp_walk, _val,
)


class SystemCollector(BaseCollector):
    name = SYSTEM

    async def collect(self, ctx: CollectContext) -> CollectResult:
        dev = ctx.device
        now = ctx.now
        metrics: list[dict] = []
        extras: dict = {"sys_object_id": None}
        try:
            async with snmp_session(dev.ip, dev.snmp_community) as snmp:
                extras["sys_object_id"] = await _snmp_str(snmp, SYS_OBJECT_ID_OID)

                # ── Aggregate CPU ── (as poller_worker.poll_device)
                cpu_found = False
                for oid, mode in CPU_OIDS:
                    val = await _snmp_get(snmp, oid)
                    if val is not None:
                        cpu = (100.0 - val) if mode == "invert" else val
                        metrics.append(_m(now, dev.id, "cpu_utilization", cpu))
                        cpu_found = True
                        break

                cpu_rows = await _snmp_walk(snmp, "1.3.6.1.2.1.25.3.3.1.2")
                core_vals = []
                for i, r in enumerate(cpu_rows):
                    v = _fval(r)
                    if v is not None:
                        core_vals.append(v)
                        metrics.append(_m(now, dev.id, "cpu_load", v, {"core": str(i)}))

                if not cpu_found and core_vals:
                    metrics.append(_m(now, dev.id, "cpu_utilization", sum(core_vals) / len(core_vals)))
                    cpu_found = True

                if not cpu_found:
                    user = await _snmp_get(snmp, "1.3.6.1.4.1.2021.11.9.0")
                    system = await _snmp_get(snmp, "1.3.6.1.4.1.2021.11.10.0")
                    if user is not None and system is not None:
                        metrics.append(_m(now, dev.id, "cpu_utilization", user + system))

                # ── Aggregate memory (UCD with buffers/cache correction) ──
                mem_found = False
                for total_oid, free_oid, buf_oid, cache_oid in MEM_OIDS_UCD:
                    total = await _snmp_get(snmp, total_oid)
                    free = await _snmp_get(snmp, free_oid)
                    if total is not None and free is not None and total > 0:
                        buffers = await _snmp_get(snmp, buf_oid) or 0
                        cached = await _snmp_get(snmp, cache_oid) or 0
                        used = total - free - buffers - cached
                        metrics.append(_m(now, dev.id, "memory_utilization", max((used / total) * 100.0, 0)))
                        mem_found = True
                        break

                # Without UCD, memory comes from the hrStorage RAM row. The
                # legacy loop read it out of the storage walk; here it is
                # read directly, so memory does not depend on how often the
                # storage component happens to be scheduled.
                if not mem_found:
                    pct = await _ram_pct_from_hr_storage(snmp)
                    if pct is not None:
                        metrics.append(_m(now, dev.id, "memory_utilization", pct))

                # ── Uptime ── host uptime first, agent uptime as fallback.
                uptime = await _snmp_get(snmp, HR_SYSTEM_UPTIME_OID)
                if not uptime:
                    uptime = await _snmp_get(snmp, UPTIME_OID)
                if uptime is not None:
                    metrics.append(_m(now, dev.id, "uptime", uptime))
                extras["uptime"] = uptime
        except Exception as e:
            return CollectResult(metrics=metrics, extras=extras,
                                 snmp_ok=bool(metrics), error=repr(e))

        answered = bool(metrics) or extras["sys_object_id"] is not None
        return CollectResult(metrics=metrics, extras=extras, snmp_ok=answered)


async def _ram_pct_from_hr_storage(snmp) -> float | None:
    """First RAM row of hrStorageTable, classified as poll_device does."""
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
        dl = descr.lower()
        if "mem" in dl or "ram" in dl or "physical" in dl:
            return (used_b / total_b) * 100.0
    return None


register(SystemCollector())

"""Top processes by memory, plus the installed-software list.

The most expensive thing a poll does and the least time-sensitive, which is
why the legacy loop only read it every PROCESS_EVERY_N_CYCLES cycles. Here
that is simply this component's longer default interval.
"""
from __future__ import annotations

from app.collection.contract import CollectContext, CollectResult, PROCESSES, register
from app.collection.core.base import BaseCollector, snmp_session
from app.collection.snmp_helpers import (
    HR_SW_INSTALLED_OID, HR_SW_PERF_CPU_OID, HR_SW_PERF_MEM_OID,
    HR_SW_RUN_NAME_OID, HR_SW_RUN_STATUS_OID, _by_index, _fval, _m,
    _snmp_bulk_walk_under, _val,
)


class ProcessesCollector(BaseCollector):
    name = PROCESSES

    async def collect(self, ctx: CollectContext) -> CollectResult:
        dev, now = ctx.device, ctx.now
        metrics: list[dict] = []
        extras: dict = {}
        try:
            async with snmp_session(dev.ip, dev.snmp_community) as snmp:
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
                    metrics.append(_m(now, dev.id, "proc_mem_kb", p["mem"], lbl))
                    metrics.append(_m(now, dev.id, "proc_cpu_time", p["cpu_time"], lbl))
                    metrics.append(_m(now, dev.id, "proc_status", p["status"], lbl))

                software = []
                for r in await _snmp_bulk_walk_under(snmp, HR_SW_INSTALLED_OID):
                    val = (_val(r) or "").strip()
                    if val:
                        software.append(val[:500])
                if software:
                    extras["software"] = software
        except Exception as e:
            return CollectResult(metrics=metrics, extras=extras, error=repr(e))
        return CollectResult(metrics=metrics, extras=extras)


register(ProcessesCollector())

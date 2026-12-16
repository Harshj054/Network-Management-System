"""hrStorageTable: disk and RAM rows, one series set per mount."""
from __future__ import annotations

from app.collection.contract import CollectContext, CollectResult, STORAGE, register
from app.collection.core.base import BaseCollector, snmp_session
from app.collection.snmp_helpers import _fval, _m, _snmp_walk, _val


class StorageCollector(BaseCollector):
    name = STORAGE
    supports_targets = True

    async def collect(self, ctx: CollectContext) -> CollectResult:
        dev, now = ctx.device, ctx.now
        metrics: list[dict] = []
        try:
            async with snmp_session(dev.ip, dev.snmp_community) as snmp:
                st_descr = await _snmp_walk(snmp, "1.3.6.1.2.1.25.2.3.1.3")
                st_units = await _snmp_walk(snmp, "1.3.6.1.2.1.25.2.3.1.4")
                st_size = await _snmp_walk(snmp, "1.3.6.1.2.1.25.2.3.1.5")
                st_used = await _snmp_walk(snmp, "1.3.6.1.2.1.25.2.3.1.6")
        except Exception as e:
            return CollectResult(error=repr(e))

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
            if not ctx.wants(descr):
                continue
            label = {"mount": descr, "type": stype}
            metrics.append(_m(now, dev.id, "storage_used_pct", pct, label))
            metrics.append(_m(now, dev.id, "storage_total_bytes", total_b, label))
            metrics.append(_m(now, dev.id, "storage_used_bytes", used_b, label))
        return CollectResult(metrics=metrics)


register(StorageCollector())

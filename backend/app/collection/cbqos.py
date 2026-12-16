"""K2 collector: Cisco class-based QoS (Task 8.2).

The policy/class tree is read when first needed, after a reboot (sysUpTime
went backwards) and every TREE_REFRESH seconds to pick up configuration
changes; in between only the statistics tables are walked. The tree is
stored in `cbqos_objects` whenever it is re-read.
"""
from __future__ import annotations

import time
from datetime import datetime

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.collection.contract import CBQOS, CollectContext, CollectResult, register
from app.collection.core.base import BaseCollector, snmp_session, subtree_exists
from app.collection.snmp_helpers import SYS_OBJECT_ID_OID, _m, _snmp_get, _snmp_str
from app.snmp import cbqos

TREE_REFRESH = 1800
SYS_UPTIME = "1.3.6.1.2.1.1.3.0"


class CbqosCollector(BaseCollector):
    name = CBQOS

    async def collect(self, ctx: CollectContext) -> CollectResult:
        dev, now = ctx.device, ctx.now
        st = ctx.state.setdefault("cbqos", {})
        extras: dict = {}
        try:
            async with snmp_session(dev.ip, dev.snmp_community, timeout=5) as snmp:
                if "supported" not in st or time.monotonic() - st.get("checked", 0) > 3600:
                    sys_oid = (await _snmp_str(snmp, SYS_OBJECT_ID_OID) or "").strip(".")
                    st["supported"] = (sys_oid.startswith("1.3.6.1.4.1.9.")
                                       and await subtree_exists(snmp, cbqos.SERVICE_POLICY))
                    st["checked"] = time.monotonic()
                    if not st["supported"] and st.get("tree"):
                        st["tree"] = []
                        extras["tree"] = []
                if not st["supported"]:
                    return CollectResult(extras=extras)
                uptime = await _snmp_get(snmp, SYS_UPTIME)
                stale = (st.get("tree") is None
                         or time.monotonic() - st.get("tree_at", 0) > TREE_REFRESH
                         or (uptime is not None and st.get("uptime") is not None
                             and uptime < st["uptime"]))
                if stale:
                    tree = await cbqos.read_structure(snmp) or []
                    st.update(tree=tree, tree_at=time.monotonic(), counters={})
                    extras["tree"] = tree
                st["uptime"] = uptime
                cm, q, p = await cbqos.read_stats(snmp)
        except Exception as e:
            return CollectResult(extras=extras, error=repr(e))
        elapsed = time.monotonic() - st.get("stats_at", 0) if st.get("stats_at") else 0
        rows, counters = cbqos.class_metrics(st["tree"], cm, q, p, st.get("counters") or {}, elapsed)
        st.update(counters=counters, stats_at=time.monotonic())
        return CollectResult(metrics=[_m(now, dev.id, n, v, lb) for n, v, lb in rows], extras=extras)

    async def apply(self, session, device, result: CollectResult, at: datetime) -> bool:
        tree = (result.extras or {}).get("tree")
        if tree is not None:
            await save_tree(session, device.id, tree, at)
        return False


async def save_tree(session, device_id: int, tree: list[dict], at: datetime) -> None:
    from app.models.telemetry import CbqosObject
    await session.execute(delete(CbqosObject).where(CbqosObject.device_id == device_id))
    if tree:
        await session.execute(pg_insert(CbqosObject), [
            {"device_id": device_id, "policy_index": n["policy_index"],
             "object_index": n["object_index"], "parent_index": n["parent_index"],
             "object_type": n["object_type"], "name": (n.get("name") or None) and n["name"][:160],
             "config_index": n.get("config_index"), "if_index": n.get("if_index"),
             "interface": (n.get("interface") or None) and n["interface"][:160],
             "direction": n.get("direction"), "detail": n.get("detail") or {}, "updated_at": at}
            for n in tree])


register(CbqosCollector())

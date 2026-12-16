"""IF-MIB interface counters and state.

Two ways to read them:

* **Walk** (the legacy method, unchanged): every column of ifTable/ifXTable,
  joined on ifIndex, filtered to the names this job owns. Cheapest when the
  job wants most of the interfaces.
* **Targeted GET**: one PDU per wanted interface carrying just its columns.
  A critical uplink polled every 30 seconds then costs one request instead of
  eleven table walks across all 48 ports of the switch it sits on.

Interfaces are identified by the same text the legacy loop labelled them
with (ifDescr, else ifName, else "if<idx>"), because that label is what the
existing history is keyed on. ifIndex is only a cached hint: it can be
renumbered by a reboot, so every targeted GET also reads the name back and a
mismatch sends the job down the walk path, which rebuilds the map.
"""
from __future__ import annotations

from app.collection.contract import CollectContext, CollectResult, INTERFACES, register
from app.collection.core.base import BaseCollector, snmp_session
from app.collection.snmp_helpers import (
    IF_DESCR_OID, IF_ERR_IN_OID, IF_ERR_OUT_OID, IF_HC_IN_OID, IF_HC_OUT_OID,
    IF_HIGH_SPEED_OID, IF_IN_OID, IF_NAME_OID, IF_OPER_STATUS_OID, IF_OUT_OID,
    IF_SPEED_OID, UPTIME_OID, _by_index, _fval, _m, _snmp_walk, _snmp_walk_under,
    _val,
)

# Above this share of the device's interfaces, walking is cheaper than GETs.
TARGETED_MAX_SHARE = 0.3

_COLUMNS = (
    ("descr", IF_DESCR_OID), ("name", IF_NAME_OID),
    ("status", IF_OPER_STATUS_OID), ("err_in", IF_ERR_IN_OID),
    ("err_out", IF_ERR_OUT_OID), ("hc_in", IF_HC_IN_OID),
    ("hc_out", IF_HC_OUT_OID), ("in", IF_IN_OID), ("out", IF_OUT_OID),
    ("hi_speed", IF_HIGH_SPEED_OID), ("speed", IF_SPEED_OID),
)


def _iface_name(idx: str, descr_row, name_row) -> str:
    return _val(descr_row) or _val(name_row) or f"if{idx}"


def _first_number(*rows):
    """The first row carrying a numeric value: the 64-bit counter if the
    agent has it, else the 32-bit one."""
    for r in rows:
        if r is not None and _fval(r) is not None:
            return r
    return None


def _rows_for(now, device_id, iface, status, err_in, err_out, in_b, out_b,
              hi_speed, speed_raw) -> list[dict]:
    """Metric rows for one interface, built exactly as poll_device builds them."""
    lbl = {"interface": iface}
    out = []
    for name, row in (
        ("if_oper_status", status), ("if_err_in", err_in), ("if_err_out", err_out),
        ("if_in_bytes", in_b), ("if_out_bytes", out_b),
    ):
        v = _fval(row) if row is not None else None
        if v is not None:
            out.append(_m(now, device_id, name, v, lbl))
    hi = _fval(hi_speed) if hi_speed is not None else None
    lo = _fval(speed_raw) if speed_raw is not None else None
    speed = (hi * 1_000_000) if hi else (lo if lo and lo < 4294967295 else None)
    if speed:
        out.append(_m(now, device_id, "if_speed_bps", speed, lbl))
    return out


class InterfacesCollector(BaseCollector):
    name = INTERFACES
    supports_targets = True

    async def collect(self, ctx: CollectContext) -> CollectResult:
        dev = ctx.device
        try:
            async with snmp_session(dev.ip, dev.snmp_community) as snmp:
                if self._can_target(ctx):
                    rows = await self._targeted(snmp, ctx)
                    if rows is not None:
                        return CollectResult(metrics=rows, extras={"method": "get"})
                return CollectResult(metrics=await self._walk(snmp, ctx),
                                     extras={"method": "walk"})
        except Exception as e:
            return CollectResult(error=repr(e))

    @staticmethod
    def _can_target(ctx: CollectContext) -> bool:
        ifmap = ctx.state.get("ifmap")
        if not ctx.targets or not ifmap:
            return False
        if any(t not in ifmap for t in ctx.targets):
            return False
        return len(ctx.targets) <= max(1, int(len(ifmap) * TARGETED_MAX_SHARE))

    async def _walk(self, snmp, ctx: CollectContext) -> list[dict]:
        """The legacy interface block, filtered to this job's names."""
        dev, now = ctx.device, ctx.now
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

        ifmap: dict[str, str] = {}
        metrics: list[dict] = []
        for idx in sorted(set(if_descr) | set(if_name),
                          key=lambda s: int(s) if s.isdigit() else 0):
            iface = _iface_name(idx, if_descr.get(idx), if_name.get(idx))
            # First index wins for a duplicated name, the same row the
            # legacy loop's history was built from.
            ifmap.setdefault(iface, idx)
            if not ctx.wants(iface):
                continue
            metrics.extend(_rows_for(
                now, dev.id, iface,
                if_status.get(idx), if_err_in.get(idx), if_err_out.get(idx),
                if_hc_in.get(idx) or if_in.get(idx),
                if_hc_out.get(idx) or if_out.get(idx),
                if_hi_speed.get(idx) if idx in if_hi_speed else None,
                if_speed.get(idx) if idx in if_speed else None,
            ))
        if ifmap:
            ctx.state["ifmap"] = ifmap
        return metrics

    async def _targeted(self, snmp, ctx: CollectContext) -> list[dict] | None:
        """GET each wanted interface's columns. None means: walk instead."""
        dev, now = ctx.device, ctx.now
        # A reboot can renumber ifIndex. sysUpTime going backwards is the
        # cheapest reliable sign of one.
        try:
            up = await snmp.get(UPTIME_OID)
            uptime = _fval(up[0]) if up else None
        except Exception:
            return None
        last = ctx.state.get("uptime")
        ctx.state["uptime"] = uptime
        if uptime is not None and last is not None and uptime < last:
            ctx.state.pop("ifmap", None)
            return None

        ifmap = ctx.state["ifmap"]
        metrics: list[dict] = []
        for target in sorted(ctx.targets):
            if not ctx.wants(target):
                continue
            idx = ifmap[target]
            try:
                rows = await snmp.get([f"{oid}.{idx}" for _, oid in _COLUMNS])
            except Exception:
                return None
            got = {}
            for (key, oid), r in zip(_COLUMNS, rows):
                # noSuchObject / noSuchInstance decode to None or to a
                # non-numeric marker; either reads as "column absent".
                got[key] = r if (r is not None and r.value is not None) else None
            if _iface_name(idx, got["descr"], got["name"]) != target:
                ctx.state.pop("ifmap", None)
                return None
            metrics.extend(_rows_for(
                now, dev.id, target, got["status"], got["err_in"], got["err_out"],
                _first_number(got["hc_in"], got["in"]),
                _first_number(got["hc_out"], got["out"]),
                got["hi_speed"], got["speed"],
            ))
        return metrics


register(InterfacesCollector())

"""K2 collector: ENTITY-MIB physical inventory (Task 8.4, RFP #34).

Serial numbers, hardware/firmware/software revisions and every module,
power supply and fan the agent lists. Ports and sensors are left out:
they are hundreds of rows per switch and the interface and panel views
already cover them. Column numbers checked against ENTITY-MIB (RFC 6933).
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.collection.contract import HARDWARE, CollectContext, CollectResult, register
from app.collection.core.base import BaseCollector, snmp_session
from app.snmp.tables import num, text, walk_table

ENT_PHYSICAL = "1.3.6.1.2.1.47.1.1.1.1"
COLS = {"description": 2, "contained_in": 4, "class": 5, "position": 6, "name": 7,
        "hw_rev": 8, "fw_rev": 9, "sw_rev": 10, "serial": 11, "manufacturer": 12,
        "model": 13, "is_fru": 16}
CLASSES = {1: "other", 2: "unknown", 3: "chassis", 4: "backplane", 5: "container",
           6: "powerSupply", 7: "fan", 8: "sensor", 9: "module", 10: "port", 11: "stack",
           12: "cpu"}
SKIP = {"port", "sensor"}
MAX_ROWS = 2000


def parse(rows: dict) -> list[dict]:
    out = []
    for idx, r in rows.items():
        if not idx.isdigit():
            continue
        cls = CLASSES.get(int(num(r.get(COLS["class"])) or 1), "other")
        if cls in SKIP:
            continue
        fru = num(r.get(COLS["is_fru"]))

        def t(key, limit):
            v = text(r.get(COLS[key]))
            return v[:limit] if v else None
        item = {
            "ent_index": int(idx), "parent_index": int(num(r.get(COLS["contained_in"])) or 0) or None,
            "position": int(p) if (p := num(r.get(COLS["position"]))) is not None and p >= 0 else None,
            "ent_class": cls, "name": t("name", 255), "description": t("description", 255),
            "model": t("model", 100), "serial": t("serial", 100), "hw_rev": t("hw_rev", 64),
            "fw_rev": t("fw_rev", 64), "sw_rev": t("sw_rev", 100),
            "manufacturer": t("manufacturer", 100),
            "is_fru": None if fru is None else int(fru) == 1,
        }
        # Containers with nothing to say (empty slots) are noise.
        if cls == "container" and not (item["model"] or item["serial"]):
            continue
        out.append(item)
    return sorted(out, key=lambda i: i["ent_index"])[:MAX_ROWS]


def chassis(components: list[dict]) -> dict | None:
    """The entity that identifies the box: the first chassis (or stack)
    with a serial, else the first top-level component with one."""
    for cls in ("chassis", "stack"):
        for c in components:
            if c["ent_class"] == cls and c.get("serial"):
                return c
    for c in components:
        if c.get("serial") and not c.get("parent_index"):
            return c
    return None


class HardwareCollector(BaseCollector):
    name = HARDWARE

    async def collect(self, ctx: CollectContext) -> CollectResult:
        dev = ctx.device
        try:
            async with snmp_session(dev.ip, dev.snmp_community, timeout=6) as snmp:
                rows = await walk_table(snmp, ENT_PHYSICAL, (COLS["class"],))
                if not rows:
                    return CollectResult(extras={"components": None})
                full = await walk_table(snmp, ENT_PHYSICAL, tuple(COLS.values()))
        except Exception as e:
            return CollectResult(error=repr(e), extras={"components": None})
        return CollectResult(extras={"components": parse(full)})

    async def apply(self, session, device, result: CollectResult, at: datetime) -> bool:
        comps = (result.extras or {}).get("components")
        if comps is None:
            return False
        return await save_components(session, device, comps, at)


async def save_components(session, device, comps: list[dict], at: datetime) -> bool:
    from app.models.telemetry import HardwareComponent
    keep = [c["ent_index"] for c in comps]
    q = delete(HardwareComponent).where(HardwareComponent.device_id == device.id)
    if keep:
        q = q.where(HardwareComponent.ent_index.notin_(keep))
    await session.execute(q)
    for c in comps:
        stmt = pg_insert(HardwareComponent).values(device_id=device.id, first_seen=at,
                                                   last_seen=at, **c)
        await session.execute(stmt.on_conflict_do_update(
            constraint="uq_hw_component",
            set_={**{k: getattr(stmt.excluded, k) for k in c if k != "ent_index"},
                  "last_seen": stmt.excluded.last_seen}))
    ch = chassis(comps)
    serial = ch["serial"] if ch else None
    if serial and device.serial_number != serial:
        device.serial_number = serial
        return True
    return False


register(HardwareCollector())

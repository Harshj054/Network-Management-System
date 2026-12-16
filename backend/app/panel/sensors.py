"""Fan and power-supply status for the device panel (Task 7.3).

Read on demand, cached for a minute per device, from whichever of these the
agent answers:

    CISCO-ENVMON-MIB      ciscoEnvMonFanStatusTable / SupplyStatusTable
    HP-ICF-CHASSIS        hpicfSensorTable (fans, power supplies)
    JUNIPER-MIB           jnxOperatingTable (fan and power rows by description)
    ENTITY-MIB + ENTITY-STATE-MIB  entPhysicalClass fan(7)/powerSupply(6) with entStateOper

plus the FortiGate hardware sensors the poller already stores as fg_sensor
metrics. Status is normalised to ok, warning, critical, absent or unknown.
"""
import asyncio
import re
import time

from app.snmp.auth import SnmpAuth, as_int, as_str, index_of, walk

CACHE_S = 60
_cache: dict[int, tuple[float, dict]] = {}

ENVMON = {"fan_descr": "1.3.6.1.4.1.9.9.13.1.4.1.2", "fan_state": "1.3.6.1.4.1.9.9.13.1.4.1.3",
          "psu_descr": "1.3.6.1.4.1.9.9.13.1.5.1.2", "psu_state": "1.3.6.1.4.1.9.9.13.1.5.1.3"}
ENVMON_STATE = {1: "ok", 2: "warning", 3: "critical", 4: "critical", 5: "absent", 6: "critical"}
HP = {"type": "1.3.6.1.4.1.11.2.14.11.1.2.6.1.2", "status": "1.3.6.1.4.1.11.2.14.11.1.2.6.1.4",
      "descr": "1.3.6.1.4.1.11.2.14.11.1.2.6.1.7"}
HP_STATE = {1: "unknown", 2: "critical", 3: "warning", 4: "ok", 5: "absent"}
JNX = {"descr": "1.3.6.1.4.1.2636.3.1.13.1.5", "state": "1.3.6.1.4.1.2636.3.1.13.1.6"}
JNX_STATE = {1: "unknown", 2: "ok", 3: "ok", 4: "warning", 5: "warning", 6: "critical", 7: "ok"}
ENT = {"class": "1.3.6.1.2.1.47.1.1.1.1.5", "name": "1.3.6.1.2.1.47.1.1.1.1.7",
       "oper": "1.3.6.1.2.1.131.1.1.1.3"}
ENT_STATE = {1: "unknown", 2: "critical", 3: "ok", 4: "warning"}


def kind_of(name: str) -> str | None:
    n = (name or "").lower()
    if re.search(r"\bfan|blower", n):
        return "fan"
    if re.search(r"power|psu|\bps\s?\d|supply|\bpwr", n):
        return "psu"
    return None


async def probe(ip: str, auth: SnmpAuth) -> list[dict]:
    from pysnmp.hlapi.asyncio import SnmpEngine
    engine = SnmpEngine()
    oids = {**{f"envmon.{k}": v for k, v in ENVMON.items()}, **{f"hp.{k}": v for k, v in HP.items()},
            **{f"jnx.{k}": v for k, v in JNX.items()}, **{f"ent.{k}": v for k, v in ENT.items()}}
    try:
        res = await asyncio.gather(*[walk(ip, auth, o, engine=engine, timeout=2, retries=0,
                                          deadline=8, max_rows=500) for o in oids.values()])
    finally:
        engine.transportDispatcher.closeDispatcher()
    raw = {k: {index_of(o, oids[k]): v for o, v in rows} for k, rows in zip(oids, res)}
    out = []
    for kind, d, s in (("fan", "envmon.fan_descr", "envmon.fan_state"),
                       ("psu", "envmon.psu_descr", "envmon.psu_state")):
        for idx, v in raw[d].items():
            out.append({"kind": kind, "name": as_str(v) or f"{kind} {idx}",
                        "status": ENVMON_STATE.get(as_int(raw[s].get(idx)), "unknown"),
                        "source": "CISCO-ENVMON-MIB"})
    for idx, v in raw["hp.descr"].items():
        name = as_str(v) or ""
        k = kind_of(name)
        if k:
            out.append({"kind": k, "name": name, "source": "HP-ICF-CHASSIS",
                        "status": HP_STATE.get(as_int(raw["hp.status"].get(idx)), "unknown")})
    for idx, v in raw["jnx.descr"].items():
        name = as_str(v) or ""
        k = kind_of(name)
        if k:
            out.append({"kind": k, "name": name, "source": "JUNIPER-MIB",
                        "status": JNX_STATE.get(as_int(raw["jnx.state"].get(idx)), "unknown")})
    if not out:
        for idx, v in raw["ent.class"].items():
            cls = as_int(v)
            if cls not in (6, 7):
                continue
            out.append({"kind": "fan" if cls == 7 else "psu",
                        "name": as_str(raw["ent.name"].get(idx)) or f"entity {idx}",
                        "status": ENT_STATE.get(as_int(raw["ent.oper"].get(idx)), "unknown"),
                        "source": "ENTITY-MIB"})
    return out


async def cached(device_id: int, ip: str, auth: SnmpAuth | None, refresh: bool = False) -> dict:
    now = time.monotonic()
    hit = _cache.get(device_id)
    if hit and not refresh and now - hit[0] < CACHE_S:
        return hit[1]
    if auth is None:
        data = {"sensors": [], "error": "No SNMP credential on this device", "checked_at": time.time()}
    else:
        try:
            data = {"sensors": await asyncio.wait_for(probe(ip, auth), 15), "error": None,
                    "checked_at": time.time()}
        except asyncio.TimeoutError:
            data = {"sensors": [], "error": "The agent did not answer in time", "checked_at": time.time()}
    _cache[device_id] = (now, data)
    if len(_cache) > 2000:
        for k in sorted(_cache, key=lambda k: _cache[k][0])[:500]:
            _cache.pop(k, None)
    return data

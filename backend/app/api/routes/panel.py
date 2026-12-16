"""Device panel view (Task 7.3, RFP #33): faceplate, live port state, fans and PSUs."""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.access import ensure_device_access
from app.core.database import get_db
from app.core.security import decrypt_value
from app.models.credential import Credential
from app.models.device import Device
from app.models.device_credential import device_credentials
from app.models.metric import Metric
from app.models.user import User
from app.panel import sensors as S
from app.panel import templates as T
from app.snmp.auth import SnmpAuth

router = APIRouter(prefix="/devices", tags=["panel"])

OPER = {1: "up", 2: "down", 3: "testing", 4: "unknown", 5: "dormant", 6: "absent", 7: "down"}

_RATES = text("""
    SELECT iface, metric_name, (v - prev_v) * 8.0 / dt AS bps
    FROM (
      SELECT labels->>'interface' AS iface, metric_name, metric_value AS v,
             lag(metric_value) OVER w AS prev_v,
             EXTRACT(EPOCH FROM timestamp - lag(timestamp) OVER w) AS dt,
             row_number() OVER (PARTITION BY metric_name, labels->>'interface'
                                ORDER BY timestamp DESC) AS rn
      FROM metrics
      WHERE device_id = :d AND metric_name IN ('if_in_bytes', 'if_out_bytes')
        AND timestamp >= :since
      WINDOW w AS (PARTITION BY metric_name, labels->>'interface' ORDER BY timestamp)
    ) s
    WHERE rn = 1 AND prev_v IS NOT NULL AND dt > 0 AND v >= prev_v
""")


async def _auth(db: AsyncSession, device_id: int) -> SnmpAuth | None:
    rows = (await db.execute(
        select(Credential).join(device_credentials, Credential.id == device_credentials.c.credential_id)
        .where(device_credentials.c.device_id == device_id,
               Credential.type.in_(["snmp_v2c", "snmp_v3"])).order_by(Credential.id)
    )).scalars().all()
    for c in rows:
        a = SnmpAuth.from_credential(c, decrypt_value)
        if a:
            return a
    return None


@router.get("/{device_id}/panel")
async def device_panel(device_id: int, sensors: bool = Query(True), refresh: bool = False,
                       db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await ensure_device_access(db, user, device_id)
    d = await db.get(Device, device_id)
    if d is None:
        raise HTTPException(status_code=404, detail="Device not found")
    since = datetime.now(timezone.utc) - timedelta(minutes=60)
    rows = (await db.execute(
        select(Metric).where(Metric.device_id == device_id, Metric.timestamp >= since,
                             Metric.metric_name.in_(["if_oper_status", "if_speed_bps",
                                                     "if_err_in", "if_err_out"]))
        .order_by(Metric.metric_name, Metric.label_hash, Metric.timestamp.desc())
        .distinct(Metric.metric_name, Metric.label_hash))).scalars().all()
    ifs: dict[str, dict] = {}
    polled = None
    for r in rows:
        name = (r.labels or {}).get("interface")
        if not name:
            continue
        ifs.setdefault(name, {})[r.metric_name] = r.metric_value
        polled = max(polled, r.timestamp) if polled else r.timestamp
    for iface, metric, bps in (await db.execute(_RATES, {"d": device_id, "since": since})).all():
        if iface in ifs and bps is not None and bps < 4e11:
            ifs[iface]["in_bps" if metric == "if_in_bytes" else "out_bps"] = round(float(bps), 1)

    def port_state(name):
        m = ifs.get(name) or {}
        st = m.get("if_oper_status")
        return {"interface": name,
                "status": OPER.get(int(st), "unknown") if st is not None else "unknown",
                "speed_bps": m.get("if_speed_bps"), "in_bps": m.get("in_bps"),
                "out_bps": m.get("out_bps"), "errors_in": m.get("if_err_in"),
                "errors_out": m.get("if_err_out")}

    sys_descr = (d.attributes or {}).get("sysDescr") if isinstance(d.attributes, dict) else None
    tpl = T.match(d.vendor, d.model, sys_descr or d.os_info)
    groups, rest = T.layout(tpl, list(ifs))
    for g in groups:
        g["ports"] = [{**p, **(port_state(p["interface"]) if p["interface"] else
                              {"status": "empty"})} for p in g["ports"]]
    summary = {"up": 0, "down": 0, "other": 0}
    for g in groups:
        for p in g["ports"]:
            if p["status"] == "up":
                summary["up"] += 1
            elif p["status"] == "down":
                summary["down"] += 1
            elif p["status"] != "empty":
                summary["other"] += 1

    # Hardware sensors: FortiGate readings already polled, then SNMP on demand.
    env = []
    sens_rows = (await db.execute(
        select(Metric).where(Metric.device_id == device_id, Metric.timestamp >= since,
                             Metric.metric_name.like("%_sensor"))
        .order_by(Metric.metric_name, Metric.label_hash, Metric.timestamp.desc())
        .distinct(Metric.metric_name, Metric.label_hash))).scalars().all()
    alarms = ((d.attributes or {}).get("Sensor alarms") or "") if isinstance(d.attributes, dict) else ""
    for r in sens_rows:
        name = (r.labels or {}).get("sensor") or r.metric_name
        k = S.kind_of(name)
        if k:
            env.append({"kind": k, "name": name, "value": r.metric_value, "source": "poller",
                        "status": "critical" if name in alarms else "ok"})
    probe = {"error": None, "checked_at": None}
    if sensors and d.snmp_status == "on":
        probe = await S.cached(d.id, d.ip_address, await _auth(db, d.id), refresh=refresh)
        env += probe["sensors"]
    elif sensors:
        probe = {"error": "SNMP is not answering on this device", "checked_at": None}
    return {
        "device": {"id": d.id, "label": d.label, "ip_address": d.ip_address, "vendor": d.vendor,
                   "model": d.model, "status": d.status, "device_type": d.device_type},
        "template": {"key": tpl["key"], "label": tpl["label"], "matched": True,
                     "psus": tpl.get("psus"), "fans": tpl.get("fans")} if tpl else
                    {"key": "generic", "label": "Generic port grid", "matched": False},
        "groups": groups,
        "other_interfaces": [port_state(n) for n in rest],
        "summary": summary,
        "fans": [e for e in env if e["kind"] == "fan"],
        "psus": [e for e in env if e["kind"] == "psu"],
        "sensor_error": probe.get("error"), "sensors_checked_at": probe.get("checked_at"),
        "polled_at": polled,
        "templates": [{"key": t["key"], "label": t["label"]} for t in T.TEMPLATES],
    }

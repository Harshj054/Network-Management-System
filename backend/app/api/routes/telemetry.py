"""WAN QoS probes (Task 8.1), CBQoS policies (Task 8.2) and the hardware
inventory of a device (Task 8.4)."""
from __future__ import annotations

from collections import defaultdict

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.access import allowed_device_ids, ensure_device_access
from app.core.database import get_db
from app.lifecycle.service import best_record_subquery, status_of
from app.models.device import Device
from app.models.telemetry import CbqosObject, HardwareComponent, LifecycleRecord, QosProbe
from app.models.user import User

router = APIRouter(tags=["telemetry"])

QOS_METRICS = ("qos_rtt_ms", "qos_jitter_ms", "qos_loss_pct", "qos_latency_ms", "qos_response_ms")
CBQOS_METRICS = ("cbqos_pre_bps", "cbqos_post_bps", "cbqos_drop_bps", "cbqos_drop_pkts",
                 "cbqos_drop_pct", "cbqos_util_pct", "cbqos_queue_depth", "cbqos_queue_drops",
                 "cbqos_police_conform_bps", "cbqos_police_exceed_bps",
                 "cbqos_police_violate_bps")


def _bucket(hours: int) -> int:
    """Seconds per chart point: about 150 points whatever the window."""
    return max(60, (hours * 3600) // 150 // 60 * 60)


def _probe(p: QosProbe) -> dict:
    return {"id": p.id, "device_id": p.device_id, "source": p.source, "key": p.probe_key,
            "name": p.name, "op_type": p.op_type, "target": p.target, "ok": p.last_ok,
            "values": p.last_values or {}, "first_seen": p.first_seen, "last_seen": p.last_seen}


@router.get("/devices/{device_id}/wan-qos")
async def device_wan_qos(device_id: int, hours: int = Query(24, ge=1, le=24 * 30),
                         db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await ensure_device_access(db, user, device_id)
    probes = (await db.execute(select(QosProbe).where(QosProbe.device_id == device_id)
                               .order_by(QosProbe.source, QosProbe.probe_key))).scalars().all()
    step = _bucket(hours)
    rows = (await db.execute(text("""
        SELECT to_timestamp(floor(extract(epoch FROM timestamp) / :step) * :step) AS t,
               metric_name, labels->>'source' AS source, labels->>'probe' AS probe,
               avg(metric_value) AS v
        FROM metrics
        WHERE device_id = :d AND metric_name = ANY(:names) AND timestamp > now() - make_interval(hours => :h)
        GROUP BY 1, 2, 3, 4 ORDER BY 1
    """), {"d": device_id, "names": list(QOS_METRICS), "h": hours, "step": step})).mappings().all()
    series: dict = defaultdict(lambda: defaultdict(list))
    for r in rows:
        series[f"{r['source']}:{r['probe']}"][r["metric_name"]].append(
            [r["t"].isoformat(), round(r["v"], 3)])
    return {"device_id": device_id, "hours": hours, "step_seconds": step,
            "probes": [_probe(p) | {"series": series.get(f"{p.source}:{p.probe_key}", {})}
                       for p in probes]}


@router.get("/wan-qos/summary")
async def wan_qos_summary(source: str | None = Query(None, max_length=8),
                          op_type: str | None = Query(None, max_length=16),
                          include_nms: bool = True,
                          db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    scope = await allowed_device_ids(db, user)
    q = select(QosProbe, Device.ip_address, Device.display_name, Device.hostname,
               Device.status).join(Device, Device.id == QosProbe.device_id)
    if scope is not None:
        q = q.where(QosProbe.device_id.in_(scope))
    if source:
        q = q.where(QosProbe.source == source)
    if op_type:
        q = q.where(QosProbe.op_type == op_type)
    if not include_nms:
        q = q.where(QosProbe.source != "nms")
    items = []
    for p, ip, dn, hn, st in (await db.execute(q.order_by(QosProbe.device_id, QosProbe.source,
                                                          QosProbe.probe_key))).all():
        items.append(_probe(p) | {"device": dn or hn or ip, "ip_address": ip, "device_status": st})
    by_source: dict = defaultdict(lambda: {"probes": 0, "failing": 0})
    for i in items:
        by_source[i["source"]]["probes"] += 1
        by_source[i["source"]]["failing"] += 1 if i["ok"] is False else 0

    def worst(key, n=10):
        ranked = [i for i in items if i["values"].get(key) is not None]
        return sorted(ranked, key=lambda i: -i["values"][key])[:n]
    return {"probes": items, "by_source": by_source,
            "worst": {"loss_pct": worst("loss_pct"), "jitter_ms": worst("jitter_ms"),
                      "rtt_ms": worst("rtt_ms"), "response_ms": worst("response_ms")},
            "failing": [i for i in items if i["ok"] is False]}


@router.get("/devices/{device_id}/qos-policies")
async def device_qos_policies(device_id: int, db: AsyncSession = Depends(get_db),
                              user: User = Depends(get_current_user)):
    await ensure_device_access(db, user, device_id)
    objs = (await db.execute(select(CbqosObject).where(CbqosObject.device_id == device_id)
                             .order_by(CbqosObject.policy_index, CbqosObject.object_index))
            ).scalars().all()
    latest = (await db.execute(text("""
        SELECT DISTINCT ON (metric_name, label_hash) metric_name, labels, metric_value, timestamp
        FROM metrics
        WHERE device_id = :d AND metric_name = ANY(:names) AND timestamp > now() - interval '30 minutes'
        ORDER BY metric_name, label_hash, timestamp DESC
    """), {"d": device_id, "names": list(CBQOS_METRICS)})).mappings().all()
    stats: dict = defaultdict(dict)
    for r in latest:
        lb = r["labels"] or {}
        stats[(lb.get("interface"), lb.get("direction"), lb.get("path"))][r["metric_name"]] = r["metric_value"]

    nodes = {(o.policy_index, o.object_index): {
        "policy_index": o.policy_index, "object_index": o.object_index, "type": o.object_type,
        "name": o.name, "interface": o.interface, "if_index": o.if_index,
        "direction": o.direction, "detail": o.detail or {}, "children": [],
        "stats": stats.get((o.interface or str(o.if_index or ""), o.direction,
                            (o.detail or {}).get("path")), {}) if o.object_type == "classmap" else {},
    } for o in objs}
    parents = {(o.policy_index, o.object_index): o.parent_index for o in objs}
    roots = []
    for (pol, obj), n in nodes.items():
        parent = parents.get((pol, obj))
        if parent and (pol, parent) in nodes:
            nodes[(pol, parent)]["children"].append(n)
        else:
            roots.append(n)
    # One entry per interface and direction, holding its service policy.
    attachments = sorted(roots, key=lambda n: (n["interface"] or "", n["direction"] or ""))
    updated = max((o.updated_at for o in objs), default=None)
    return {"device_id": device_id, "policies": attachments, "tree_updated_at": updated,
            "classes": sum(1 for o in objs if o.object_type == "classmap"),
            "nested": any((o.detail or {}).get("depth", 0) > 1 for o in objs)}


@router.get("/devices/{device_id}/qos-policies/series")
async def qos_class_series(device_id: int, path: str = Query(..., max_length=500),
                           interface: str = Query(..., max_length=160),
                           direction: str = Query(..., max_length=8),
                           hours: int = Query(6, ge=1, le=24 * 30),
                           db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    await ensure_device_access(db, user, device_id)
    step = _bucket(hours)
    rows = (await db.execute(text("""
        SELECT to_timestamp(floor(extract(epoch FROM timestamp) / :step) * :step) AS t,
               metric_name, avg(metric_value) AS v
        FROM metrics
        WHERE device_id = :d AND metric_name = ANY(:names)
          AND labels->>'path' = :path AND labels->>'interface' = :iface
          AND labels->>'direction' = :dir AND timestamp > now() - make_interval(hours => :h)
        GROUP BY 1, 2 ORDER BY 1
    """), {"d": device_id, "names": list(CBQOS_METRICS), "path": path, "iface": interface,
           "dir": direction, "h": hours, "step": step})).mappings().all()
    series: dict = defaultdict(list)
    for r in rows:
        series[r["metric_name"]].append([r["t"].isoformat(), round(r["v"], 3)])
    return {"path": path, "interface": interface, "direction": direction, "step_seconds": step,
            "series": series}


def _rec(r: LifecycleRecord | None) -> dict | None:
    if r is None:
        return None
    return {"id": r.id, "product_id": r.product_id, "match_type": r.match_type,
            "vendor": r.vendor, "description": r.description, "announced": r.announced,
            "end_of_sale": r.end_of_sale, "end_of_sw_maintenance": r.end_of_sw_maintenance,
            "end_of_security": r.end_of_security, "last_day_of_support": r.last_day_of_support,
            "replacement": r.replacement, "url": r.url, "source": r.source,
            "status": status_of(r)}


@router.get("/devices/{device_id}/hardware")
async def device_hardware(device_id: int, db: AsyncSession = Depends(get_db),
                          user: User = Depends(get_current_user)):
    await ensure_device_access(db, user, device_id)
    return await hardware_view(db, device_id)


async def hardware_view(db: AsyncSession, device_id: int) -> dict:
    """Components and lifecycle for one device; also used by reports."""
    device = await db.get(Device, device_id)
    comps = (await db.execute(select(HardwareComponent, best_record_subquery(HardwareComponent.model))
                              .where(HardwareComponent.device_id == device_id)
                              .order_by(HardwareComponent.ent_index))).all()
    dev_rec_id = (await db.execute(select(best_record_subquery(Device.model))
                                   .where(Device.id == device_id))).scalar()
    rec_ids = {r for _, r in comps if r} | ({dev_rec_id} if dev_rec_id else set())
    recs = {r.id: r for r in (await db.execute(select(LifecycleRecord).where(
        LifecycleRecord.id.in_(rec_ids)))).scalars()} if rec_ids else {}
    items = [{"ent_index": c.ent_index, "parent_index": c.parent_index, "position": c.position,
              "class": c.ent_class, "name": c.name, "description": c.description,
              "model": c.model, "serial": c.serial, "hw_rev": c.hw_rev, "fw_rev": c.fw_rev,
              "sw_rev": c.sw_rev, "manufacturer": c.manufacturer, "is_fru": c.is_fru,
              "last_seen": c.last_seen, "lifecycle": _rec(recs.get(rid))} for c, rid in comps]
    counts: dict = defaultdict(int)
    for i in items:
        counts[i["class"]] += 1
    worst = sorted((i["lifecycle"]["status"] for i in items if i["lifecycle"]),
                   key=["end_of_support", "end_of_sale", "announced", "supported"].index)
    return {"device_id": device_id, "serial_number": device.serial_number if device else None,
            "model": device.model if device else None,
            "lifecycle": _rec(recs.get(dev_rec_id)), "components": items, "counts": counts,
            "modules_worst_status": worst[0] if worst else None}

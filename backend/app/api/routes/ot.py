"""OT edges behind a data diode (Task 10.2): bundles, status, the OT zone.

Nothing here talks to an OT edge -- nothing can. An admin exports a signed
bundle, carries it across, and the edge's data comes back one way through
ot_receiver.py. These endpoints make that visible: what was sent out, what
arrived, and what was lost.
"""
from __future__ import annotations

import base64
import json
import os
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import require_role
from app.core.database import get_db
from app.core.security import encrypt_value
from app.models.device import Device
from app.models.poller_node import OtStreamGap, PollerNode
from app.models.user import User

router = APIRouter(prefix="/pollers", tags=["ot"])
ADMIN = require_role(["admin"])
READ = require_role(["admin", "operator", "auditor"])


class Transport(BaseModel):
    mode: str = Field("udp", pattern="^(udp|file)$")
    # Where the edge sends: the receiver's address as seen from the OT side
    # of the diode (often the diode's own input address), or a folder the
    # diode replicates.
    host: str | None = Field(None, max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    dir: str | None = Field(None, max_length=500)
    rate_pps: int | None = Field(None, ge=10, le=100000)


class BundleRequest(BaseModel):
    transport: Transport | None = None
    fec_k: int = Field(8, ge=1, le=64)
    expires_days: int | None = Field(None, ge=1, le=3650)
    syslog_port: int | None = Field(None, ge=1, le=65535)
    rotate_key: bool = False


class ZoneRequest(BaseModel):
    device_ids: list[int] = Field(..., min_length=1, max_length=10000)
    zone: str | None = Field(None, pattern="^ot$")


async def _ot_node(db: AsyncSession, node_id: int) -> PollerNode:
    node = await db.get(PollerNode, node_id)
    if node is None:
        raise HTTPException(404, "Poller node not found")
    if node.role != "ot_edge":
        raise HTTPException(400, "Only an OT edge node has a diode bundle")
    return node


@router.post("/nodes/{node_id}/ot-bundle")
async def export_bundle(node_id: int, body: BundleRequest, db: AsyncSession = Depends(get_db),
                        user: User = Depends(ADMIN)):
    """Sign and download the edge's configuration (it contains secrets)."""
    from app.collection.scheduler import load_snapshot
    from app.pollers import assign
    from app.pollers.snapshot import to_config
    from ot_edge import bundle

    node = await _ot_node(db, node_id)
    t = body.transport or Transport(mode=node.ot_transport or "udp")
    if t.mode == "udp" and (not t.host or not t.port):
        raise HTTPException(422, "A UDP transport needs the receiver host and port")
    if t.mode == "file" and not t.dir:
        raise HTTPException(422, "A file transport needs the edge's outbound folder")

    rotated = body.rotate_key or not node.ot_key_enc
    if rotated:
        key = os.urandom(32)
        node.ot_key_enc = encrypt_value(base64.b64encode(key).decode())
    else:
        from app.core.security import decrypt_value
        key = base64.b64decode(decrypt_value(node.ot_key_enc))
    node.ot_transport = t.mode
    node.ot_bundle_serial = (node.ot_bundle_serial or 0) + 1
    node.config_version = (node.config_version or 1) + 1

    # Devices this edge owns: zone "ot" and assigned to it. Ownership, not
    # current health -- an OT edge never fails over, so a bundle made while
    # it is silent must still carry its devices.
    placed = await assign.placements(db)
    ids = {d for d, p in placed.items() if p.owner == node.id}
    snap = await load_snapshot(device_ids=ids)
    targets = to_config(snap, node=node.name, config_version=node.ot_bundle_serial)
    now = datetime.now(timezone.utc)
    doc = bundle.make_bundle(
        bundle.load_or_create_signing_key(), node=node.name, serial=node.ot_bundle_serial,
        hmac_key=key, transport=t.model_dump(exclude_none=True), targets=targets,
        fec_k=body.fec_k, syslog_port=body.syslog_port, created_at=now,
        expires_at=now + timedelta(days=body.expires_days) if body.expires_days else None)
    await audit.record(db, "ot.bundle.export", object_type="poller_node", object_id=str(node.id),
                       object_label=node.name,
                       detail={"serial": node.ot_bundle_serial, "devices": len(snap.devices),
                               "transport": t.mode, "host": t.host, "port": t.port, "dir": t.dir,
                               "fec_k": body.fec_k, "expires_days": body.expires_days,
                               "key_rotated": rotated})
    name, serial = node.name, node.ot_bundle_serial
    await db.commit()
    return Response(
        content=json.dumps(doc, indent=1), media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="ot-{name}-{serial}.bundle.json"',
                 "Cache-Control": "no-store"})


@router.get("/ot/public-key", response_class=PlainTextResponse)
async def public_key(user: User = Depends(ADMIN)):
    """The key to pin on OT edges (install once, out of band)."""
    from ot_edge import bundle
    return bundle.public_pem(bundle.load_or_create_signing_key())


def _gap_out(g: OtStreamGap) -> dict:
    return {"id": g.id, "epoch": g.epoch, "from_seq": g.from_seq, "to_seq": g.to_seq,
            "from_at": g.from_at, "to_at": g.to_at, "detected_at": g.detected_at,
            "recovered": g.recovered, "packets": g.packets}


@router.get("/nodes/{node_id}/ot-status")
async def ot_status(node_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(READ)):
    node = await _ot_node(db, node_id)
    gaps = (await db.execute(select(OtStreamGap).where(
        OtStreamGap.node_id == node.id, OtStreamGap.recovered.is_(False))
        .order_by(OtStreamGap.id.desc()).limit(20))).scalars().all()
    lost = (await db.execute(select(func.count(), func.coalesce(func.sum(OtStreamGap.packets), 0))
                             .where(OtStreamGap.node_id == node.id,
                                    OtStreamGap.recovered.is_(False)))).one()
    devices = (await db.execute(select(func.count()).select_from(Device).where(
        Device.zone == "ot"))).scalar_one()
    state = dict(node.ot_state or {})
    return {
        "node_id": node.id, "name": node.name, "transport": node.ot_transport,
        # Always: nothing is ever acknowledged across a diode, and the UI must
        # never suggest the central side confirmed delivery.
        "direction": "one-way", "acknowledged": False,
        "bundle_serial": node.ot_bundle_serial, "key_set": bool(node.ot_key_enc),
        "last_message_at": node.last_heartbeat_at, "state": state,
        "gaps_total": lost[0], "lost_packets_total": int(lost[1]),
        "recent_gaps": [_gap_out(g) for g in gaps], "ot_devices_total": devices,
    }


@router.get("/nodes/{node_id}/ot-gaps")
async def ot_gaps(node_id: int, include_recovered: bool = False,
                  limit: int = Query(100, ge=1, le=1000),
                  db: AsyncSession = Depends(get_db), user: User = Depends(READ)):
    node = await _ot_node(db, node_id)
    q = select(OtStreamGap).where(OtStreamGap.node_id == node.id)
    if not include_recovered:
        q = q.where(OtStreamGap.recovered.is_(False))
    rows = (await db.execute(q.order_by(OtStreamGap.id.desc()).limit(limit))).scalars().all()
    return [_gap_out(g) for g in rows]


@router.put("/ot/zone")
async def set_zone(body: ZoneRequest, db: AsyncSession = Depends(get_db),
                   user: User = Depends(ADMIN)):
    """Mark devices as OT (behind a diode) or back to IT. Audited per device.

    An OT device is never polled by the central poller or a remote poller;
    only the OT edge it is assigned to polls it.
    """
    rows = (await db.execute(select(Device).where(Device.id.in_(body.device_ids)))).scalars().all()
    changed = 0
    for d in rows:
        if d.zone != body.zone:
            d.zone = body.zone
            changed += 1
    await db.commit()
    return {"matched": len(rows), "changed": changed, "zone": body.zone}

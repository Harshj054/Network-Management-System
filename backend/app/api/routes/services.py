"""Detected protocols and services (Task 6.1, RFP #4)."""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import OPERATIONS_ROLES, get_current_user, require_role
from app.core.access import allowed_device_ids, ensure_can_change, ensure_device_access
from app.core.database import get_db
from app.models.device import Device
from app.models.discovery import DeviceService
from app.models.user import User

router = APIRouter(tags=["services"])


def _out(s: DeviceService) -> dict:
    return {"id": s.id, "service": s.service, "port": s.port, "transport": s.transport,
            "banner": s.banner, "detail": s.detail or {},
            "first_seen_at": s.first_seen_at, "last_seen_at": s.last_seen_at}


def _roles(rows: list[DeviceService]) -> list[str]:
    import discovery_probes
    return discovery_probes.roles_for([{"service": r.service, "detail": r.detail or {}}
                                       for r in rows])


@router.get("/devices/{device_id}/services")
async def device_services(device_id: int, db: AsyncSession = Depends(get_db),
                          user: User = Depends(get_current_user)):
    await ensure_device_access(db, user, device_id)
    rows = (await db.execute(select(DeviceService).where(DeviceService.device_id == device_id)
                             .order_by(DeviceService.port, DeviceService.service))).scalars().all()
    return {"device_id": device_id, "services": [_out(r) for r in rows], "roles": _roles(rows),
            "last_seen_at": max((r.last_seen_at for r in rows), default=None)}


@router.post("/devices/{device_id}/services/scan")
async def scan_device_services(device_id: int, db: AsyncSession = Depends(get_db),
                               user: User = Depends(require_role(OPERATIONS_ROLES))):
    """Probe one device now and save what answers."""
    import discovery_probes
    await ensure_can_change(db, user, device_id)
    device = await db.get(Device, device_id)
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")
    result = await discovery_probes.probe_host(device.ip_address)
    count = await discovery_probes.save_services(db, device_id, result)
    await audit.record(db, "device.services.scan", object_type="device",
                       object_id=str(device_id), object_label=device.label,
                       detail={"ip_address": device.ip_address, "found": count,
                               "services": sorted({s["service"] for s in result["services"]}),
                               "roles": result["roles"]})
    await db.commit()
    return await device_services(device_id, db, user)


@router.get("/discovery/services")
async def services_summary(service: str | None = Query(None, max_length=24),
                           limit: int = Query(500, ge=1, le=5000),
                           db: AsyncSession = Depends(get_db),
                           user: User = Depends(get_current_user)):
    """Counts per service across the estate, and the devices offering one."""
    scope = await allowed_device_ids(db, user)
    base = select(DeviceService.service, func.count(func.distinct(DeviceService.device_id)))
    if scope is not None:
        base = base.where(DeviceService.device_id.in_(scope))
    counts = dict((await db.execute(base.group_by(DeviceService.service))).all())
    devices = []
    if service:
        q = (select(DeviceService, Device).join(Device, Device.id == DeviceService.device_id)
             .where(DeviceService.service == service).order_by(Device.ip_address).limit(limit))
        if scope is not None:
            q = q.where(DeviceService.device_id.in_(scope))
        for s, d in (await db.execute(q)).all():
            devices.append({"device_id": d.id, "device": d.label, "ip_address": d.ip_address,
                            **_out(s)})
    return {"counts": counts, "devices": devices}

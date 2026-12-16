import asyncio
import ipaddress
import json
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.access import (
    allowed_device_ids,
    actionable_device_ids,
    ensure_can_change,
    ensure_device_access,
    refuse_if_restricted,
)
from app.alarms.parents import check_parent
from app.core.database import get_db
from app.core.device_query import query_devices
from app.core.metric_purge import purge_in_background
from app.api.deps import ACTION_ROLES, require_role, get_current_user
from app.models.device import Device
from app.models.credential import Credential
from app.models.installed_software import InstalledSoftware
from app.models.user import User
from app.schemas.device import (
    DeviceCreate, DeviceOut, DeviceQueryPage, DeviceType, DeviceUpdate,
)
from app.core.security import decrypt_value
from app.models.device_credential import device_credentials

router = APIRouter(prefix="/devices", tags=["devices"])


async def _attach_credentials(db: AsyncSession, device: Device, credential_ids: list[int]):
    device.credentials.clear()
    if credential_ids:
        result = await db.execute(select(Credential).where(Credential.id.in_(credential_ids)))
        device.credentials = list(result.scalars().all())


@router.get("", response_model=list[DeviceOut])
async def list_devices(
    cidr: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """List devices, optionally narrowed to a subnet.

    `cidr` is additive: omitting it returns exactly what this endpoint has
    always returned. Filtering happens in Python rather than SQL because
    `ip_address` is a String column, so an `inet` comparison would need a cast
    that hard-errors on any malformed row; at inventory scale this is
    microseconds, and a bad stored value degrades to "no match".
    """
    result = await db.execute(select(Device).order_by(Device.id))
    devices = list(result.scalars().all())

    scope = await allowed_device_ids(db, user)
    if scope is not None:
        devices = [d for d in devices if d.id in scope]

    if cidr is None:
        return devices

    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid subnet: {exc}") from exc

    def in_net(device: Device) -> bool:
        try:
            return ipaddress.ip_address(device.ip_address) in net
        except ValueError:
            return False

    return [d for d in devices if in_net(d)]


@router.get("/query", response_model=DeviceQueryPage)
async def query_inventory_devices(
    q: str | None = Query(None, max_length=200),
    status: str = Query("all", max_length=20),
    column_filters: str | None = Query(None, description="JSON object of column filters"),
    group_id: int | None = None,
    branch_id: int | None = None,
    sort: str = Query("ip_address", max_length=32),
    order: Literal["asc", "desc"] = "asc",
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    include_uptime: bool = True,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """The Inventory list: one page, already filtered and sorted.

    Unlike /devices this returns a small row (no full credential objects, no
    audit attributes) and a `counts` object for the status tabs, so the page
    never has to download and re-derive the whole estate.
    """
    try:
        filters = json.loads(column_filters) if column_filters else {}
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid column filters") from exc
    if not isinstance(filters, dict):
        raise HTTPException(status_code=400, detail="Invalid column filters")
    return await query_devices(
        db, user, q=q, status=status, column_filters=filters,
        group_id=group_id, branch_id=branch_id, sort=sort, order=order,
        limit=limit, offset=offset, include_uptime=include_uptime,
    )


FILTER_KEYS = {"q", "status", "column_filters", "group_id", "branch_id", "sort", "order"}


async def _ids_from_filters(db: AsyncSession, user: User, filters: dict) -> list[int]:
    """Resolve a "select all matching" action without sending ids to the browser."""
    kwargs = {k: v for k, v in filters.items() if k in FILTER_KEYS}
    if isinstance(kwargs.get("column_filters"), str):
        kwargs["column_filters"] = json.loads(kwargs["column_filters"] or "{}")
    result = await query_devices(
        db, user, ids_only=True, include_uptime=False, limit=1, **kwargs
    )
    return result["ids"]


class RescanRequest(BaseModel):
    device_ids: list[int] = []
    all: bool = False
    filters: dict | None = None


@router.post("/rescan")
async def rescan_devices(
    body: RescanRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(ACTION_ROLES)),
):
    """Force re-ping + SNMP fingerprint for specific devices or all devices."""
    from discovery_worker import scan_host

    if body.filters:
        ids = await _ids_from_filters(db, user, body.filters)
        result = await db.execute(select(Device).where(Device.id.in_(ids))) if ids else None
    elif body.all:
        result = await db.execute(select(Device))
    elif body.device_ids:
        result = await db.execute(select(Device).where(Device.id.in_(body.device_ids)))
    else:
        return []
    if result is None:
        return []

    devices = result.scalars().all()
    scope = await actionable_device_ids(db, user)
    if scope is not None:
        devices = [d for d in devices if d.id in scope]
    if not devices:
        return []

    cred_result = await db.execute(
        select(Credential).where(Credential.type.in_(["snmp_v2c", "snmp_v3"]))
    )
    creds = cred_result.scalars().all()
    communities: list[tuple[int, str]] = []
    for c in creds:
        if c.community_string:
            try:
                plain = decrypt_value(c.community_string)
            except Exception:
                plain = c.community_string
            communities.append((c.id, plain))

    sem = asyncio.Semaphore(20)

    async def scan_one(device: Device):
        async with sem:
            return device, await scan_host(device.ip_address, communities, None)

    scan_tasks = await asyncio.gather(*[scan_one(d) for d in devices], return_exceptions=True)

    now = datetime.now(timezone.utc)
    results = []
    for item in scan_tasks:
        if isinstance(item, Exception):
            continue
        device, scan = item
        snmp_hit = bool(scan.get("hostname") or scan.get("vendor"))
        device.status = "up" if scan["status"] == "up" else "down"
        device.snmp_status = "on" if snmp_hit else ("off" if scan["status"] == "up" else device.snmp_status)
        if scan.get("hostname"):
            device.hostname = scan["hostname"]
        if scan.get("vendor"):
            device.vendor = scan["vendor"]
        if scan.get("model"):
            device.model = scan["model"]
        if scan.get("os_info"):
            device.os_info = scan["os_info"]
        device.updated_at = now

        # Link the matched SNMP credential if not already linked
        cred_id = scan.get("_credential_id")
        if cred_id and snmp_hit:
            existing = await db.execute(
                select(device_credentials).where(
                    device_credentials.c.device_id == device.id,
                    device_credentials.c.credential_id == cred_id,
                )
            )
            if existing.first() is None:
                await db.execute(
                    device_credentials.insert().values(device_id=device.id, credential_id=cred_id)
                )

        results.append({
            "device_id": device.id,
            "ip_address": device.ip_address,
            "status": device.status,
            "snmp_status": device.snmp_status,
            "hostname": device.hostname,
            "vendor": device.vendor,
            "model": device.model,
            "os_info": device.os_info,
            "detail": scan.get("detail", ""),
        })

    await db.commit()
    return results


@router.get("/{device_id}", response_model=DeviceOut)
async def get_device(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await ensure_device_access(db, user, device_id)
    result = await db.execute(select(Device).where(Device.id == device_id))
    device = result.scalar_one_or_none()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


@router.post("", response_model=DeviceOut, status_code=status.HTTP_201_CREATED)
async def create_device(
    body: DeviceCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    refuse_if_restricted(user, "Ask an administrator to add devices")
    data = body.model_dump(exclude={"credential_ids"})
    credentials = []
    if body.credential_ids:
        credentials = list((await db.execute(
            select(Credential).where(Credential.id.in_(body.credential_ids))
        )).scalars().all())
    # Set before the insert. Calling _attach_credentials on the new row made
    # SQLAlchemy lazy-load its empty collection outside the async context,
    # which failed every manual add with a 500 (MissingGreenlet).
    device = Device(**data, credentials=credentials)
    db.add(device)
    await db.commit()
    await db.refresh(device)
    return device


BULK_TYPE_LIMIT = 1000


class BulkTypeRequest(BaseModel):
    device_ids: list[int] = Field(min_length=1, max_length=BULK_TYPE_LIMIT)
    device_type: DeviceType | None = None


@router.post("/bulk-type", response_model=list[DeviceOut])
async def bulk_set_type(
    body: BulkTypeRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    """Give several devices the same role (switch, server, ...) at once.

    Same rights as editing one device. Each change goes through the ORM, so
    the audit trail records every device individually.
    """
    ids = sorted(set(body.device_ids))
    await ensure_can_change(db, user, *ids)
    devices = (await db.execute(select(Device).where(Device.id.in_(ids)))).scalars().all()
    if len(devices) != len(ids):
        raise HTTPException(status_code=404, detail="Some of these devices no longer exist. Reload and try again.")
    for d in devices:
        d.device_type = body.device_type
    await db.commit()
    for d in devices:
        await db.refresh(d)
    return devices


class BulkFlagsRequest(BaseModel):
    device_ids: list[int] = Field(default_factory=list, max_length=BULK_TYPE_LIMIT)
    filters: dict | None = None
    is_critical: bool | None = None
    is_hidden: bool | None = None


@router.post("/bulk-flags", response_model=list[DeviceOut])
async def bulk_set_flags(
    body: BulkFlagsRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    """Mark or unmark several devices as critical, or hide or unhide them.

    Fields left out are not changed. Same rights as editing one device, and
    each device is audited individually.
    """
    changes = body.model_dump(include={"is_critical", "is_hidden"}, exclude_none=True)
    if not changes:
        raise HTTPException(status_code=422, detail="Nothing to change")
    ids = (await _ids_from_filters(db, user, body.filters)) if body.filters else sorted(set(body.device_ids))
    if not ids:
        return []
    await ensure_can_change(db, user, *ids)
    devices = (await db.execute(select(Device).where(Device.id.in_(ids)))).scalars().all()
    if len(devices) != len(ids):
        raise HTTPException(status_code=404, detail="Some of these devices no longer exist. Reload and try again.")
    for d in devices:
        for k, v in changes.items():
            setattr(d, k, v)
    await db.commit()
    for d in devices:
        await db.refresh(d)
    return devices


class BulkParentRequest(BaseModel):
    device_ids: list[int] = Field(default_factory=list, min_length=1, max_length=BULK_TYPE_LIMIT)
    # None removes the parent.
    parent_device_id: int | None = None


class ParentAssignment(BaseModel):
    device_id: int
    parent_device_id: int | None = None


class BulkParentsRequest(BaseModel):
    """Different parents for different devices: accepting "Suggest parents"."""
    assignments: list[ParentAssignment] = Field(default_factory=list, min_length=1,
                                                max_length=BULK_TYPE_LIMIT)


@router.post("/bulk-parent", response_model=list[DeviceOut])
async def bulk_set_parent(
    body: BulkParentRequest | BulkParentsRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    """Set (or clear) the parent device of several devices at once.

    Either one parent for `device_ids`, or `assignments`, one per device.
    Each device is audited individually, as with editing one.
    """
    if isinstance(body, BulkParentRequest):
        plan = {d: body.parent_device_id for d in dict.fromkeys(body.device_ids)}
    else:
        plan = {a.device_id: a.parent_device_id for a in body.assignments}
    ids = sorted(plan)
    await ensure_can_change(db, user, *ids)
    for parent in {p for p in plan.values() if p is not None}:
        await ensure_device_access(db, user, parent)
    for device_id, parent in plan.items():
        await check_parent(db, device_id, parent, pending=plan)
    devices = (await db.execute(select(Device).where(Device.id.in_(ids)))).scalars().all()
    if len(devices) != len(ids):
        raise HTTPException(status_code=404, detail="Some of these devices no longer exist. Reload and try again.")
    for d in devices:
        d.parent_device_id = plan[d.id]
    await db.commit()
    for d in devices:
        await db.refresh(d)
    return devices


@router.put("/{device_id}", response_model=DeviceOut)
async def update_device(
    device_id: int,
    body: DeviceUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "operator"])),
):
    await ensure_can_change(db, user, device_id)
    fields = body.model_fields_set
    if "display_name" in fields and user.role != "admin":
        raise HTTPException(status_code=403, detail="Only administrators can rename devices")
    # A new address could move the device out of the groups this account holds.
    if "ip_address" in fields:
        refuse_if_restricted(user, "Ask an administrator to change a device's IP address")
    result = await db.execute(select(Device).where(Device.id == device_id))
    device = result.scalar_one_or_none()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    updates = body.model_dump(exclude_unset=True, exclude={"credential_ids", "custom_fields"})
    if "site_id" in updates and updates["site_id"] is not None:
        from app.models.geo import Site
        if await db.get(Site, updates["site_id"]) is None:
            raise HTTPException(status_code=404, detail="Site not found")
    if body.custom_fields:
        from app.api.routes.custom_fields import apply_custom_values
        await apply_custom_values(db, device, body.custom_fields)
    if "parent_device_id" in updates:
        await check_parent(db, device_id, updates["parent_device_id"])
        if updates["parent_device_id"] is not None:
            await ensure_device_access(db, user, updates["parent_device_id"])
    if "display_name" in updates:
        updates["display_name"] = (updates["display_name"] or "").strip() or None
    for field, value in updates.items():
        setattr(device, field, value)
    if body.credential_ids is not None:
        await _attach_credentials(db, device, body.credential_ids)
    await db.commit()
    await db.refresh(device)
    return device


BULK_DELETE_LIMIT = 1000


class BulkDeleteRequest(BaseModel):
    device_ids: list[int] = Field(default_factory=list, max_length=BULK_DELETE_LIMIT)
    filters: dict | None = None


def _label(device: Device) -> str:
    return (device.display_name or "").strip() or (device.hostname or "").strip() or device.ip_address


def _name_list(labels: list[str], shown: int = 5) -> str:
    head = ", ".join(labels[:shown])
    return head if len(labels) <= shown else f"{head} and {len(labels) - shown} more"


@router.post("/bulk-delete")
async def bulk_delete_devices(
    body: BulkDeleteRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "auditor"])),
):
    """Delete several devices in one transaction: all of them, or none.

    Each device goes through the ORM, as a single delete does, so the audit
    trail records every one individually. Their alerts, syslogs and links go
    with them through the foreign keys' ON DELETE CASCADE; their metric
    history, far larger, is purged in the background after the commit.
    """
    ids = set(await _ids_from_filters(db, user, body.filters)) if body.filters else set(body.device_ids)
    if not ids:
        return {"deleted": 0}

    # A device outside the account's scope is reported as missing, the same
    # 404 a single delete gives, so this cannot be used to probe for devices.
    visible = await allowed_device_ids(db, user)
    if visible is not None:
        ids_visible = ids & visible
    else:
        ids_visible = ids
    devices = (
        await db.execute(select(Device).where(Device.id.in_(ids_visible)))
    ).scalars().all()
    missing = len(ids) - len(devices)
    if missing:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail=(f"1 of the selected devices no longer exists. " if missing == 1 else
                    f"{missing} of the selected devices no longer exist. ")
                   + "Reload the inventory and try again. Nothing was deleted.",
        )

    writable = await actionable_device_ids(db, user)
    if writable is not None:
        view_only = sorted((d for d in devices if d.id not in writable), key=_label)
        if view_only:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                detail=f"You have view-only access to {len(view_only)} of the selected "
                       f"device{'s' if len(view_only) != 1 else ''}: "
                       f"{_name_list([_label(d) for d in view_only])}. "
                       f"Deselect them and try again. Nothing was deleted.",
            )

    for device in devices:
        await db.delete(device)
    await db.commit()
    # Their metric history is removed afterwards, in batches: deleting it here
    # is what used to keep this request open for minutes.
    purge_in_background(d.id for d in devices)
    return {"deleted": len(devices)}


@router.delete("/{device_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_device(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(["admin", "auditor"])),
):
    await ensure_can_change(db, user, device_id)
    result = await db.execute(select(Device).where(Device.id == device_id))
    device = result.scalar_one_or_none()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    await db.delete(device)
    await db.commit()
    purge_in_background([device_id])


@router.get("/uptime/all")
async def devices_uptime(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Reachability duration for every device, in one request.

    Two different measurements, deliberately distinguished:

      device    the host's own boot time, from hrSystemUptime where the
                agent implements it and sysUpTime otherwise. Only the ~18
                devices that answer SNMP have it, and it survives our
                outages. Note that sysUpTime measures the *agent's* uptime,
                so on a device that only answers that one, restarting snmpd
                resets this figure without the host having rebooted.
      observed  how long *we* have seen the current state hold, from the
                recorded transitions. Available for every device, and the
                only thing a ping-only host can offer.

    The inventory prefers `device` and falls back to `observed`, labelling
    which it showed. Served as its own endpoint rather than widened onto
    /devices because the uptime sample lives in `metrics`, and joining it
    per row would put a metrics scan behind the plain device list.
    """
    rows = (await db.execute(text("""
        SELECT d.id,
               d.status,
               d.snmp_status,
               d.state_since,
               u.metric_value AS device_uptime_ticks,
               u.timestamp    AS uptime_sampled_at
        FROM devices d
        LEFT JOIN LATERAL (
          SELECT m.metric_value, m.timestamp
          FROM metrics m
          WHERE m.device_id = d.id
            AND m.metric_name = 'uptime'
            AND m.timestamp > now() - interval '1 hour'
          ORDER BY m.timestamp DESC
          LIMIT 1
        ) u ON true
    """))).mappings()

    scope = await allowed_device_ids(db, user)
    out = []
    for r in rows:
        if scope is not None and r["id"] not in scope:
            continue
        # sysUpTime is TimeTicks: hundredths of a second since boot.
        ticks = r["device_uptime_ticks"]
        out.append({
            "id": r["id"],
            "status": r["status"],
            "snmp_status": r["snmp_status"],
            "state_since": r["state_since"].isoformat() if r["state_since"] else None,
            "device_uptime_seconds": (float(ticks) / 100.0) if ticks is not None else None,
            "uptime_sampled_at": (
                r["uptime_sampled_at"].isoformat() if r["uptime_sampled_at"] else None
            ),
        })
    return out


@router.get("/{device_id}/software")
async def get_device_software(
    device_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await ensure_device_access(db, user, device_id)
    result = await db.execute(
        select(InstalledSoftware)
        .where(InstalledSoftware.device_id == device_id)
        .order_by(InstalledSoftware.software_name)
    )
    rows = result.scalars().all()
    return [{"id": r.id, "software_name": r.software_name, "discovered_at": r.discovered_at.isoformat() if r.discovered_at else None} for r in rows]

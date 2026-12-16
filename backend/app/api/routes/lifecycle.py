"""EoL/EoS lifecycle records (Task 8.4, RFP #34)."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import get_current_user, require_role
from app.core.access import allowed_device_ids
from app.core.database import get_db
from app.core.security import decrypt_value
from app.lifecycle import eox, service
from app.models.credential import Credential
from app.models.device import Device
from app.models.telemetry import HardwareComponent, LifecycleRecord
from app.models.user import User

router = APIRouter(prefix="/lifecycle", tags=["lifecycle"])
ADMIN = require_role(["admin"])
MAX_CSV_BYTES = 5 * 1024 * 1024
STATUSES = ("end_of_support", "end_of_sale", "announced", "supported")


class RecordIn(BaseModel):
    product_id: str = Field(..., min_length=1, max_length=100)
    match_type: str = Field("exact", pattern="^(exact|prefix)$")
    vendor: str | None = Field(None, max_length=100)
    description: str | None = Field(None, max_length=255)
    announced: date | None = None
    end_of_sale: date | None = None
    end_of_sw_maintenance: date | None = None
    end_of_security: date | None = None
    last_day_of_support: date | None = None
    replacement: str | None = Field(None, max_length=100)
    url: str | None = Field(None, max_length=500, pattern=r"^https?://")
    notes: str | None = Field(None, max_length=2000)

    @field_validator("product_id")
    @classmethod
    def _pid(cls, v):
        v = v.strip().upper()
        if not v:
            raise ValueError("product_id is required")
        return v


def _out(r: LifecycleRecord, devices: int | None = None) -> dict:
    return {"id": r.id, "product_id": r.product_id, "match_type": r.match_type, "vendor": r.vendor,
            "description": r.description, "announced": r.announced, "end_of_sale": r.end_of_sale,
            "end_of_sw_maintenance": r.end_of_sw_maintenance, "end_of_security": r.end_of_security,
            "last_day_of_support": r.last_day_of_support, "replacement": r.replacement,
            "url": r.url, "source": r.source, "notes": r.notes, "updated_at": r.updated_at,
            "status": service.status_of(r), "devices": devices}


@router.get("/records")
async def list_records(q: str | None = Query(None, max_length=100),
                       status: str | None = Query(None, max_length=16),
                       db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    stmt = select(LifecycleRecord).order_by(LifecycleRecord.product_id)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(or_(LifecycleRecord.product_id.ilike(like),
                              LifecycleRecord.description.ilike(like),
                              LifecycleRecord.vendor.ilike(like)))
    recs = (await db.execute(stmt)).scalars().all()
    scope = await allowed_device_ids(db, user)
    inner = select(service.best_record_subquery(Device.model).label("rid")).select_from(Device)
    if scope is not None:
        inner = inner.where(Device.id.in_(scope))
    sub = inner.subquery()
    counts = dict((await db.execute(select(sub.c.rid, func.count()).group_by(sub.c.rid))).all())
    out = [_out(r, counts.get(r.id, 0)) for r in recs]
    if status:
        out = [o for o in out if o["status"] == status]
    return out


@router.post("/records", status_code=201)
async def create_record(body: RecordIn, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    exists = (await db.execute(select(LifecycleRecord).where(
        LifecycleRecord.product_id == body.product_id,
        LifecycleRecord.match_type == body.match_type))).scalar_one_or_none()
    if exists:
        raise HTTPException(409, "A record for this product ID already exists")
    rec = LifecycleRecord(**body.model_dump(), source="manual")
    db.add(rec)
    await db.flush()
    await audit.record(db, "lifecycle_record.create", object_type="lifecycle_record",
                       object_id=str(rec.id), object_label=rec.product_id,
                       detail=body.model_dump(mode="json"))
    await db.commit()
    return _out(rec)


@router.put("/records/{record_id}")
async def update_record(record_id: int, body: RecordIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(ADMIN)):
    rec = await db.get(LifecycleRecord, record_id)
    if rec is None:
        raise HTTPException(404, "Record not found")
    for k, v in body.model_dump().items():
        setattr(rec, k, v)
    rec.source = "manual"
    await db.commit()
    await db.refresh(rec)
    return _out(rec)


@router.delete("/records/{record_id}", status_code=204)
async def delete_record(record_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    rec = await db.get(LifecycleRecord, record_id)
    if rec is None:
        raise HTTPException(404, "Record not found")
    await db.delete(rec)
    await db.commit()


@router.get("/template.csv")
async def template(user: User = Depends(get_current_user)):
    body = ("product_id,match_type,vendor,description,announced,end_of_sale,end_of_sw_maintenance,"
            "end_of_security,last_day_of_support,replacement,url,notes\n"
            "WS-C2960X-48FPD-L,exact,Cisco,Catalyst 2960-X 48 port PoE,2022-04-29,2022-10-31,"
            "2023-10-31,2025-10-31,2027-10-31,C9200-48P-E,https://www.cisco.com/,\n")
    return Response(body, media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="lifecycle-template.csv"'})


@router.post("/import")
async def import_csv(file: UploadFile = File(...), dry_run: bool = Query(False),
                     db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    raw = await file.read(MAX_CSV_BYTES + 1)
    if len(raw) > MAX_CSV_BYTES:
        raise HTTPException(413, "The file is larger than 5 MB")
    try:
        rows, errors = service.parse_csv(raw)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if dry_run:
        return {"dry_run": True, "valid": len(rows), "errors": errors[:200],
                "preview": rows[:20]}
    result = await service.upsert(db, rows)
    await audit.record(db, "lifecycle.import", object_type="lifecycle_record",
                       object_label=(file.filename or "upload.csv")[:120],
                       detail={"filename": (file.filename or "")[:200], "rows": len(rows),
                               **result, "rejected": len(errors)})
    await db.commit()
    return {**result, "rejected": len(errors), "errors": errors[:200]}


class EoxSync(BaseModel):
    credential_id: int


@router.post("/eox-sync")
async def eox_sync(body: EoxSync, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    cred = await db.get(Credential, body.credential_id)
    if cred is None or cred.type != "cisco_eox":
        raise HTTPException(422, "Choose a credential of type cisco_eox")
    if not cred.username or not cred.password:
        raise HTTPException(422, "The credential needs a client ID and client secret")
    models = set((await db.execute(select(Device.model).where(
        Device.model.isnot(None), Device.vendor.ilike("%cisco%")))).scalars())
    models |= set((await db.execute(select(HardwareComponent.model).where(
        HardwareComponent.model.isnot(None),
        or_(HardwareComponent.manufacturer.ilike("%cisco%"),
            HardwareComponent.device_id.in_(select(Device.id).where(Device.vendor.ilike("%cisco%"))))
    ))).scalars())
    pids = sorted({m.strip().upper() for m in models if m and m.strip() and len(m) <= 60})
    if not pids:
        return {"product_ids": 0, "created": 0, "updated": 0, "not_found": []}
    try:
        records, missing = await eox.fetch(cred.username, decrypt_value(cred.password), pids)
    except Exception as e:
        raise HTTPException(502, f"Cisco EoX lookup failed: {e}")
    result = await service.upsert(db, records)
    await audit.record(db, "lifecycle.eox_sync", object_type="lifecycle_record",
                       object_label="Cisco EoX", detail={"credential_id": cred.id,
                                                         "product_ids": len(pids), **result,
                                                         "not_found": len(missing)})
    await db.commit()
    return {"product_ids": len(pids), **result, "not_found": missing[:500]}


async def device_lifecycle_rows(db: AsyncSession, scope: set[int] | None,
                                status: str | None = None, days: int | None = None) -> list[dict]:
    """Devices with a lifecycle record, worst first. Shared with reports."""
    rid = service.best_record_subquery(Device.model).label("rid")
    stmt = select(Device.id, Device.ip_address, Device.display_name, Device.hostname,
                  Device.vendor, Device.model, Device.serial_number, Device.location, rid)
    if scope is not None:
        stmt = stmt.where(Device.id.in_(scope))
    rows = (await db.execute(stmt)).all()
    ids = {r.rid for r in rows if r.rid}
    recs = {r.id: r for r in (await db.execute(select(LifecycleRecord).where(
        LifecycleRecord.id.in_(ids)))).scalars()} if ids else {}
    today = date.today()
    out = []
    for r in rows:
        rec = recs.get(r.rid)
        if rec is None:
            continue
        st = service.status_of(rec, today)
        if status and st != status:
            continue
        if days is not None:
            limit = today + timedelta(days=days)
            if not ((rec.end_of_sale and rec.end_of_sale <= limit)
                    or (rec.last_day_of_support and rec.last_day_of_support <= limit)):
                continue
        out.append({"device_id": r.id, "device": r.display_name or r.hostname or r.ip_address,
                    "ip_address": r.ip_address, "vendor": r.vendor, "model": r.model,
                    "serial_number": r.serial_number, "location": r.location, "status": st,
                    "product_id": rec.product_id, "end_of_sale": rec.end_of_sale,
                    "end_of_security": rec.end_of_security,
                    "last_day_of_support": rec.last_day_of_support,
                    "replacement": rec.replacement})
    order = {s: i for i, s in enumerate(STATUSES)}
    out.sort(key=lambda o: (order.get(o["status"], 9),
                            o["last_day_of_support"] or o["end_of_sale"] or date.max))
    return out


@router.get("/devices")
async def lifecycle_devices(status: str | None = Query(None, max_length=16),
                            days: int | None = Query(None, ge=0, le=3650),
                            db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    return await device_lifecycle_rows(db, await allowed_device_ids(db, user), status, days)


@router.get("/summary")
async def lifecycle_summary(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    scope = await allowed_device_ids(db, user)
    rows = await device_lifecycle_rows(db, scope)
    by: dict = defaultdict(int)
    for r in rows:
        by[r["status"]] += 1
    today = date.today()

    def within(n, key):
        return sum(1 for r in rows if r[key] and today < r[key] <= today + timedelta(days=n))
    total_q = select(func.count()).select_from(Device)
    if scope is not None:
        total_q = total_q.where(Device.id.in_(scope))
    total = (await db.execute(total_q)).scalar() or 0
    mod_q = select(HardwareComponent.model, func.count()).where(HardwareComponent.model.isnot(None))
    if scope is not None:
        mod_q = mod_q.where(HardwareComponent.device_id.in_(scope))
    return {"devices": total, "with_record": len(rows), "without_record": total - len(rows),
            "by_status": by,
            "eos_within": {d: within(d, "end_of_sale") for d in (90, 180, 365)},
            "eol_within": {d: within(d, "last_day_of_support") for d in (90, 180, 365)},
            "records": (await db.execute(select(func.count()).select_from(LifecycleRecord))).scalar(),
            "modules_with_model": sum(c for _, c in (await db.execute(
                mod_q.group_by(HardwareComponent.model))).all())}

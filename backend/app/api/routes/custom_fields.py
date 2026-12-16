"""Custom inventory fields and CSV field import (Task 6.1, RFP #1).

Definitions: GET/POST/PUT/DELETE /inventory/fields (changes are admin-only).
Values: PUT /devices/{id} {"custom_fields": {...}}, or a CSV import here,
or the CSV columns of a discovery scan (applied once the scan has saved).
"""
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import get_current_user, require_role
from app.core import custom_fields as CF
from app.core.access import allowed_device_ids
from app.core.database import get_db
from app.models.device import Device
from app.models.discovery import CustomFieldDefinition
from app.models.user import User

router = APIRouter(prefix="/inventory/fields", tags=["inventory-fields"])

MAX_IMPORT_ROWS = 20000


class FieldIn(BaseModel):
    label: str = Field(..., min_length=1, max_length=80)
    key: str | None = Field(None, max_length=48)
    field_type: str = Field("text", pattern="^(text|number|boolean|date|choice)$")
    choices: list[str] = Field(default_factory=list, max_length=200)
    csv_aliases: list[str] = Field(default_factory=list, max_length=20)
    show_in_inventory: bool = True
    sort_order: int = Field(100, ge=0, le=10000)

    @field_validator("choices", "csv_aliases")
    @classmethod
    def _strip(cls, v):
        out = []
        for x in v:
            x = str(x).strip()[:120]
            if x and x not in out:
                out.append(x)
        return out


class FieldOut(BaseModel):
    id: int
    key: str
    label: str
    field_type: str
    choices: list[str]
    csv_aliases: list[str]
    show_in_inventory: bool
    sort_order: int
    used_by: int = 0
    model_config = {"from_attributes": True}


class PreviewIn(BaseModel):
    headers: list[str] = Field(..., min_length=1, max_length=200)


class ImportRow(BaseModel):
    ip: str = Field(..., max_length=64)
    # {target: raw value}, target being a standard field or "cf:<key>".
    values: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class ImportIn(BaseModel):
    rows: list[ImportRow] = Field(..., min_length=1, max_length=MAX_IMPORT_ROWS)


async def load_defs(db: AsyncSession) -> dict[str, CustomFieldDefinition]:
    rows = (await db.execute(
        select(CustomFieldDefinition).order_by(CustomFieldDefinition.sort_order,
                                               CustomFieldDefinition.id)
    )).scalars().all()
    return {d.key: d for d in rows}


async def apply_custom_values(db: AsyncSession, device: Device, values: dict,
                              defs: dict | None = None, *, record: bool = True) -> dict:
    """Coerce and set {key: raw}. 422 on an unknown key or bad value."""
    defs = defs if defs is not None else await load_defs(db)
    coerced = {}
    for key, raw in values.items():
        d = defs.get(key)
        if d is None:
            raise HTTPException(status_code=422, detail=f"Unknown custom field {key!r}")
        try:
            coerced[key] = CF.coerce(d, raw)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    changes = CF.set_custom(device, coerced)
    if changes and record:
        await audit.record(
            db, "device.custom_fields.update",
            object_type="device", object_id=str(device.id), object_label=device.label,
            detail={"changes": {k: {"old": o, "new": n} for k, (o, n) in changes.items()}},
        )
    return changes


async def apply_rows(db: AsyncSession, user: User | None, rows: list[dict]) -> dict:
    """Apply CSV rows ({"ip", "values"}) to devices that already exist.

    Standard targets: display_name (admins only, like the rename), hostname,
    location, device_type, latitude, longitude, site (by name, created on
    first use). Custom targets: "cf:<key>". Returns counts and per-row errors.
    """
    from app.models.geo import Site

    defs = await load_defs(db)
    scope = await allowed_device_ids(db, user) if user is not None else None
    ips = {}
    errors: list[dict] = []
    for i, r in enumerate(rows):
        ip = CF.valid_ip(r.get("ip", ""))
        if ip is None:
            errors.append({"row": i + 1, "ip": str(r.get("ip"))[:64], "error": "Not an IP address"})
            continue
        ips[ip] = (i, r.get("values") or {})
    devices = {}
    keys = list(ips)
    for start in range(0, len(keys), 5000):
        for d in (await db.execute(
            select(Device).where(Device.ip_address.in_(keys[start:start + 5000]))
        )).scalars():
            devices[d.ip_address] = d
    sites = {s.name.lower(): s for s in (await db.execute(select(Site))).scalars()}
    unknown, updated, skipped_scope, sites_created = [], 0, 0, 0
    custom_changes = 0
    for ip, (i, values) in ips.items():
        dev = devices.get(ip)
        if dev is None:
            unknown.append(ip)
            continue
        if scope is not None and dev.id not in scope:
            skipped_scope += 1
            continue
        touched = False
        cf_values = {}
        try:
            for target, raw in values.items():
                if target.startswith("cf:"):
                    key = target[3:]
                    d = defs.get(key)
                    if d is None:
                        raise ValueError(f"Unknown custom field {key!r}")
                    cf_values[key] = CF.coerce(d, raw)
                    continue
                if target not in CF.STANDARD_FIELDS:
                    continue
                if target == "display_name" and (user is None or user.role != "admin"):
                    continue
                v = CF.parse_standard(target, raw)
                if v is None:
                    continue
                if target == "site":
                    site = sites.get(v.lower())
                    if site is None:
                        site = Site(name=v[:120])
                        db.add(site)
                        await db.flush()
                        sites[v.lower()] = site
                        sites_created += 1
                    if dev.site_id != site.id:
                        dev.site_id = site.id
                        touched = True
                elif getattr(dev, target) != v:
                    setattr(dev, target, v)
                    touched = True
        except ValueError as e:
            errors.append({"row": i + 1, "ip": ip, "error": str(e)})
            continue
        changes = CF.set_custom(dev, cf_values)
        if changes:
            touched = True
            custom_changes += len(changes)
        updated += int(touched)
    return {
        "rows": len(rows), "updated": updated, "unknown_ips": unknown[:200],
        "unknown_count": len(unknown), "out_of_scope": skipped_scope,
        "errors": errors[:200], "error_count": len(errors),
        "sites_created": sites_created, "custom_values_changed": custom_changes,
    }


async def _used_by(db: AsyncSession) -> dict[str, int]:
    rows = await db.execute(text(
        "SELECT k, count(*) FROM devices, jsonb_object_keys("
        "  CASE WHEN jsonb_typeof(attributes->'custom') = 'object' "
        "       THEN attributes->'custom' ELSE '{}'::jsonb END) AS k GROUP BY k"))
    return {k: n for k, n in rows.all()}


@router.get("", response_model=list[FieldOut])
async def list_fields(db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    used = await _used_by(db)
    return [FieldOut.model_validate(d).model_copy(update={"used_by": used.get(k, 0)})
            for k, d in (await load_defs(db)).items()]


@router.post("", response_model=FieldOut, status_code=status.HTTP_201_CREATED)
async def create_field(body: FieldIn, db: AsyncSession = Depends(get_db),
                       _: User = Depends(require_role(["admin"]))):
    key = (body.key or "").strip().lower() or CF.slug(body.label)
    if not CF.KEY_RE.match(key):
        raise HTTPException(status_code=422, detail="Key: lower-case letters, digits and _; starts with a letter")
    if body.field_type == "choice" and not body.choices:
        raise HTTPException(status_code=422, detail="A choice field needs at least one choice")
    if (await db.execute(select(CustomFieldDefinition).where(
            func.lower(CustomFieldDefinition.key) == key))).scalar_one_or_none():
        raise HTTPException(status_code=409, detail=f"A field with key {key!r} already exists")
    d = CustomFieldDefinition(key=key, **body.model_dump(exclude={"key"}))
    db.add(d)
    await db.commit()
    await db.refresh(d)
    return d


@router.put("/{field_id}", response_model=FieldOut)
async def update_field(field_id: int, body: FieldIn, db: AsyncSession = Depends(get_db),
                       _: User = Depends(require_role(["admin"]))):
    d = await db.get(CustomFieldDefinition, field_id)
    if d is None:
        raise HTTPException(status_code=404, detail="Field not found")
    if body.key and body.key != d.key:
        raise HTTPException(status_code=422, detail="A field's key cannot change")
    if body.field_type != d.field_type:
        used = (await _used_by(db)).get(d.key, 0)
        if used:
            raise HTTPException(status_code=409,
                                detail=f"{used} devices have a value; clear them before changing the type")
    if body.field_type == "choice" and not body.choices:
        raise HTTPException(status_code=422, detail="A choice field needs at least one choice")
    for k, v in body.model_dump(exclude={"key"}).items():
        setattr(d, k, v)
    await db.commit()
    await db.refresh(d)
    return FieldOut.model_validate(d).model_copy(update={"used_by": (await _used_by(db)).get(d.key, 0)})


@router.delete("/{field_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_field(field_id: int, db: AsyncSession = Depends(get_db),
                       _: User = Depends(require_role(["admin"]))):
    """Removes the definition and every device's value for it."""
    d = await db.get(CustomFieldDefinition, field_id)
    if d is None:
        raise HTTPException(status_code=404, detail="Field not found")
    cleared = (await db.execute(text(
        "UPDATE devices SET attributes = attributes #- ARRAY['custom', :k] "
        "WHERE attributes->'custom' ? :k"), {"k": d.key})).rowcount
    await db.delete(d)
    await audit.record(db, "inventory.field.values_cleared", object_type="custom_field",
                       object_id=str(field_id), object_label=d.label,
                       detail={"key": d.key, "devices": cleared})
    await db.commit()


@router.post("/csv/preview")
async def preview_csv(body: PreviewIn, db: AsyncSession = Depends(get_db),
                      _: User = Depends(get_current_user)):
    """Suggested header → target mapping, and every target on offer."""
    defs = await load_defs(db)
    targets = [{"value": "ip", "label": "IP address", "kind": "ip"}]
    targets += [{"value": f, "label": f.replace("_", " ").capitalize(), "kind": "standard"}
                for f in CF.STANDARD_FIELDS]
    targets += [{"value": f"cf:{k}", "label": d.label, "kind": "custom", "field_type": d.field_type}
                for k, d in defs.items()]
    return {"mapping": CF.suggest_mapping(body.headers, defs.values()), "targets": targets}


@router.post("/import")
async def import_csv(body: ImportIn, db: AsyncSession = Depends(get_db),
                     user: User = Depends(require_role(["admin", "operator"]))):
    """Set fields on existing devices from CSV rows; unknown addresses are reported."""
    result = await apply_rows(db, user, [r.model_dump() for r in body.rows])
    await audit.record(
        db, "inventory.fields.import", object_type="custom_field", object_id="csv",
        object_label=f"CSV · {len(body.rows):,} rows",
        detail={k: v for k, v in result.items() if k not in ("unknown_ips", "errors")},
    )
    await db.commit()
    return result

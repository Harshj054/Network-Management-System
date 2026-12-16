"""Maintenance windows API (Task 3.1, RFP #20).

Operators schedule windows for devices they may change; group, branch and
estate-wide windows are for administrators. Every write re-materialises the
window's occurrences and tells every process (Redis version + K4 event).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.alarms.pipeline import _load_scopes
from app.api.deps import OPERATIONS_ROLES, get_current_user, require_role
from app.core.access import allowed_device_ids, ensure_can_change
from app.core.database import get_db
from app.maintenance import service
from app.maintenance.schedule import Rule, describe, expand
from app.models.device import Device
from app.models.maintenance import MaintenanceOccurrence, MaintenanceWindow
from app.models.subnet_group import SubnetBranch, SubnetGroup
from app.models.user import User
from app.schemas.maintenance import OccurrenceOut, PreviewOut, WindowIn, WindowOut

router = APIRouter(prefix="/maintenance", tags=["maintenance"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _check_scope(db: AsyncSession, user: User, body: WindowIn) -> None:
    if body.scope_type == "device":
        if user.role not in OPERATIONS_ROLES:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Not allowed")
        found = set((await db.execute(select(Device.id).where(
            Device.id.in_(body.scope_ids)))).scalars().all())
        missing = set(body.scope_ids) - found
        if missing:
            raise HTTPException(status.HTTP_404_NOT_FOUND,
                                detail=f"Device(s) not found: {', '.join(map(str, sorted(missing)))}")
        await ensure_can_change(db, user, *body.scope_ids)
        return
    if user.role != "admin" or user.restricted:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            detail="Only an administrator can schedule group, branch or estate-wide maintenance")
    model = {"group": SubnetGroup, "branch": SubnetBranch}.get(body.scope_type)
    if model is not None:
        found = set((await db.execute(select(model.id).where(
            model.id.in_(body.scope_ids)))).scalars().all())
        missing = set(body.scope_ids) - found
        if missing:
            raise HTTPException(status.HTTP_404_NOT_FOUND,
                                detail=f"{body.scope_type.title()}(s) not found: "
                                       f"{', '.join(map(str, sorted(missing)))}")


async def _can_change_window(db: AsyncSession, user: User, w: MaintenanceWindow) -> None:
    if w.scope_type == "device":
        if user.role not in OPERATIONS_ROLES:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Not allowed")
        await ensure_can_change(db, user, *(w.scope_ids or []))
    elif user.role != "admin" or user.restricted:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            detail="Only an administrator can change this window")


async def _visible(db: AsyncSession, user: User):
    """A filter for restricted accounts: device windows touching their devices."""
    scope = await allowed_device_ids(db, user)
    if scope is None:
        return lambda w: True
    return lambda w: w.scope_type != "device" or bool(set(w.scope_ids or ()) & scope)


async def _decorate(db: AsyncSession, windows: list[MaintenanceWindow]) -> list[WindowOut]:
    now = _now()
    ids = [w.id for w in windows]
    occs = (await db.execute(select(MaintenanceOccurrence).where(
        MaintenanceOccurrence.window_id.in_(ids),
        MaintenanceOccurrence.ends_at > now).order_by(MaintenanceOccurrence.starts_at)
    )).scalars().all() if ids else []
    current, upcoming = {}, {}
    for o in occs:
        if o.starts_at <= now:
            current.setdefault(o.window_id, o)
        else:
            upcoming.setdefault(o.window_id, o)

    dev_ids = {i for w in windows if w.scope_type == "device" for i in (w.scope_ids or ())}
    grp_ids = {i for w in windows if w.scope_type == "group" for i in (w.scope_ids or ())}
    br_ids = {i for w in windows if w.scope_type == "branch" for i in (w.scope_ids or ())}
    dev_names = {d.id: d.label for d in (await db.execute(
        select(Device).where(Device.id.in_(dev_ids)))).scalars().all()} if dev_ids else {}
    grp_names = dict((await db.execute(select(SubnetGroup.id, SubnetGroup.name).where(
        SubnetGroup.id.in_(grp_ids)))).all()) if grp_ids else {}
    br_names = dict((await db.execute(select(SubnetBranch.id, SubnetBranch.name).where(
        SubnetBranch.id.in_(br_ids)))).all()) if br_ids else {}
    scopes = await _load_scopes(db) if (grp_ids or br_ids or any(
        w.scope_type == "all" for w in windows)) else {}
    users = {u.id: u.username for u in (await db.execute(select(User).where(
        User.id.in_({w.created_by for w in windows if w.created_by})))).scalars().all()}

    out = []
    for w in windows:
        o = WindowOut.model_validate(w)
        o.schedule_text = describe(Rule.of(w))
        o.current = OccurrenceOut.model_validate(current[w.id]) if w.id in current else None
        o.next = OccurrenceOut.model_validate(upcoming[w.id]) if w.id in upcoming else None
        o.state = ("disabled" if not w.enabled else "active" if o.current
                   else "upcoming" if o.next else "ended")
        if w.scope_type == "device":
            o.scope_labels = [dev_names.get(i, f"#{i}") for i in w.scope_ids or ()]
            o.device_count = len(w.scope_ids or ())
        elif w.scope_type == "all":
            o.scope_labels = ["All devices"]
            o.device_count = len(scopes)
        else:
            names = grp_names if w.scope_type == "group" else br_names
            o.scope_labels = [names.get(i, f"#{i}") for i in w.scope_ids or ()]
            occ = service.Occ(id=0, window_id=w.id, name=w.name, starts_at=now, ends_at=now,
                              scope_type=w.scope_type, scope_ids=frozenset(w.scope_ids or ()),
                              components=None, suppress_polling=True, suppress_alarms=True,
                              pause_sla=True)
            o.device_count = sum(1 for d, sc in scopes.items() if occ.covers(d, sc))
        o.created_by_name = users.get(w.created_by)
        out.append(o)
    return out


# ── Reads ──────────────────────────────────────────────────────────────────

@router.get("", response_model=list[WindowOut])
async def list_windows(
    state: str | None = Query(None, pattern="^(active|upcoming|ended|disabled)$"),
    device_id: int | None = None,
    q: str | None = Query(None, max_length=100),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stmt = select(MaintenanceWindow).order_by(MaintenanceWindow.starts_at.desc())
    if q:
        stmt = stmt.where(MaintenanceWindow.name.ilike(f"%{q}%"))
    windows = (await db.execute(stmt)).scalars().all()
    visible = await _visible(db, user)
    windows = [w for w in windows if visible(w)]
    out = await _decorate(db, windows)
    if device_id is not None:
        scopes = await _load_scopes(db)
        sc = scopes.get(device_id)
        out = [o for o in out if service.Occ(
            id=0, window_id=o.id, name=o.name, starts_at=o.starts_at, ends_at=o.starts_at,
            scope_type=o.scope_type, scope_ids=frozenset(o.scope_ids or ()), components=None,
            suppress_polling=True, suppress_alarms=True, pause_sla=True).covers(device_id, sc)]
    if state:
        out = [o for o in out if o.state == state]
    order = {"active": 0, "upcoming": 1, "disabled": 2, "ended": 3}
    out.sort(key=lambda o: (order[o.state],
                            (o.current or o.next).starts_at.timestamp() if (o.current or o.next)
                            else -o.starts_at.timestamp()))
    return out


@router.get("/active")
async def active_now(db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)):
    """Devices in maintenance right now, for the Inventory and Topology badges."""
    covered = await service.covered_devices(_now())
    scope = await allowed_device_ids(db, user)
    out = {}
    for dev, occs in covered.items():
        if scope is not None and dev not in scope:
            continue
        out[str(dev)] = [{"window_id": o.window_id, "name": o.name,
                          "ends_at": o.ends_at.isoformat(),
                          "components": sorted(o.components) if o.components else None,
                          "suppress_polling": o.suppress_polling,
                          "suppress_alarms": o.suppress_alarms, "pause_sla": o.pause_sla}
                         for o in occs]
    return {"at": _now().isoformat(), "devices": out}


@router.get("/occurrences", response_model=list[OccurrenceOut])
async def occurrences(
    start: datetime | None = None, end: datetime | None = None,
    device_id: int | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    now = _now()
    start = start or now - timedelta(days=7)
    end = end or now + timedelta(days=30)
    if end <= start or end - start > timedelta(days=400):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Choose a range of up to 400 days")
    rows = (await db.execute(select(MaintenanceOccurrence).where(
        MaintenanceOccurrence.starts_at < end, MaintenanceOccurrence.ends_at > start
    ).order_by(MaintenanceOccurrence.starts_at).limit(5000))).scalars().all()
    scope = await allowed_device_ids(db, user)
    if device_id is not None or scope is not None:
        scopes = await _load_scopes(db)
        keep = []
        for r in rows:
            o = service.Occ.from_row(r)
            if device_id is not None and not o.covers(device_id, scopes.get(device_id)):
                continue
            if scope is not None and o.scope_type == "device" and not (o.scope_ids & scope):
                continue
            keep.append(r)
        rows = keep
    return rows


@router.post("/preview", response_model=PreviewOut)
async def preview(body: WindowIn, _: User = Depends(require_role(OPERATIONS_ROLES))):
    """The next occurrences a window would have, without saving it."""
    rule = Rule(starts_at=body.starts_at, duration_minutes=body.duration_minutes,
                recurrence=body.recurrence, interval=body.interval,
                weekdays=tuple(body.weekdays) if body.weekdays else None,
                month_day=body.month_day, until_date=body.until_date,
                occurrence_count=body.occurrence_count, timezone=body.timezone)
    spans = expand(rule, max(_now(), body.starts_at) - timedelta(minutes=body.duration_minutes),
                   _now() + timedelta(days=400))[:12]
    return PreviewOut(schedule_text=describe(rule),
                      occurrences=[{"starts_at": s, "ends_at": e} for s, e in spans])


@router.get("/{window_id}", response_model=WindowOut)
async def get_window(window_id: int, db: AsyncSession = Depends(get_db),
                     user: User = Depends(get_current_user)):
    w = await db.get(MaintenanceWindow, window_id)
    if w is None or not (await _visible(db, user))(w):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Window not found")
    return (await _decorate(db, [w]))[0]


# ── Writes ─────────────────────────────────────────────────────────────────

async def _after_write(db: AsyncSession, w: MaintenanceWindow, *, removed=False) -> None:
    await service.materialise(db, w, _now(), removed=removed)


@router.post("", response_model=WindowOut, status_code=status.HTTP_201_CREATED)
async def create_window(body: WindowIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(OPERATIONS_ROLES))):
    await _check_scope(db, user, body)
    w = MaintenanceWindow(**body.model_dump(), created_by=user.id)
    db.add(w)
    await db.flush()
    await _after_write(db, w)
    await db.commit()
    await db.refresh(w)
    await service.changed()
    return (await _decorate(db, [w]))[0]


@router.put("/{window_id}", response_model=WindowOut)
async def update_window(window_id: int, body: WindowIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(OPERATIONS_ROLES))):
    w = await db.get(MaintenanceWindow, window_id)
    if w is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Window not found")
    await _can_change_window(db, user, w)
    await _check_scope(db, user, body)
    for k, v in body.model_dump().items():
        setattr(w, k, v)
    await db.flush()
    await _after_write(db, w)
    await db.commit()
    await db.refresh(w)
    await service.changed()
    return (await _decorate(db, [w]))[0]


@router.post("/{window_id}/end", response_model=WindowOut)
async def end_window_now(window_id: int, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require_role(OPERATIONS_ROLES))):
    """Finish the running occurrence early (later ones still happen)."""
    w = await db.get(MaintenanceWindow, window_id)
    if w is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Window not found")
    await _can_change_window(db, user, w)
    ended = await service.end_now(db, w, _now())
    if not ended:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This window is not running")
    await audit.record(db, "maintenance.end", object_type="maintenance_window",
                       object_id=str(w.id), object_label=w.name[:255],
                       detail={"ended_at": _now().isoformat()})
    await db.commit()
    await service.changed()
    await db.refresh(w)
    return (await _decorate(db, [w]))[0]


@router.delete("/{window_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_window(window_id: int, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(OPERATIONS_ROLES))):
    """Delete the window. A running occurrence ends now; past ones stay as
    the SLA record (with no window)."""
    w = await db.get(MaintenanceWindow, window_id)
    if w is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Window not found")
    await _can_change_window(db, user, w)
    await _after_write(db, w, removed=True)
    await db.delete(w)
    await db.commit()
    await service.changed()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

"""Link groups: primary/secondary link SLAs (Task 3.3, RFP #21).

Admins and operators who may change every member's device configure a
group; anyone who can see the devices can read the figures.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import OPERATIONS_ROLES, get_current_user, require_role
from app.core.access import allowed_device_ids, ensure_can_change, ensure_device_access
from app.core.database import get_db
from app.models.device import Device
from app.models.sla import LinkGroup, LinkGroupMember
from app.models.user import User
from app.schemas.sla import LinkGroupIn, LinkGroupOut, MemberOut
from app.sla import links
from app.sla.calendar import period_bounds

router = APIRouter(prefix="/link-groups", tags=["links"])


def _now():
    return datetime.now(timezone.utc)


def _json_fig(f: dict | None) -> dict | None:
    if f is None:
        return None
    out = dict(f)
    out["outage_log"] = [{**o, "from": o["from"].isoformat(), "to": o["to"].isoformat()}
                         for o in f.get("outage_log", [])][-200:]
    return out


async def _out(db, g: LinkGroup, start=None, end=None, figures=True) -> LinkGroupOut:
    o = LinkGroupOut.model_validate(g)
    ids = {m.device_id for m in g.members}
    devs = {d.id: d for d in (await db.execute(select(Device).where(
        Device.id.in_(ids)))).scalars().all()} if ids else {}
    states = await links.current_states(db, list(g.members))
    members = []
    for m in g.members:
        mo = MemberOut.model_validate(m)
        d = devs.get(m.device_id)
        mo.device_label, mo.ip_address = (d.label, d.ip_address) if d else (None, None)
        mo.current_state, mo.state_since = states.get(m.id, ("unknown", None))
        members.append(mo)
    o.members = members
    o.current_state = links.group_state([s for s, _ in states.values()])
    if figures:
        if start is None:
            start, pe = period_bounds(g.period, _now())
            end = min(_now(), pe)
        fig = await links.group_figures(db, g, start, end)
        o.period_figures = {
            "start": start, "end": end,
            "combined": _json_fig(fig.get("combined")),
            "members": {str(k): _json_fig(v) for k, v in fig.get("members", {}).items()},
        }
    return o


async def _check_members(db, user: User, body: LinkGroupIn) -> None:
    ids = {m.device_id for m in body.members}
    found = set((await db.execute(select(Device.id).where(Device.id.in_(ids)))).scalars().all())
    if ids - found:
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            detail=f"Device(s) not found: {', '.join(map(str, sorted(ids - found)))}")
    await ensure_can_change(db, user, *ids)


def _members(body: LinkGroupIn) -> list[LinkGroupMember]:
    return [LinkGroupMember(position=i, **m.model_dump()) for i, m in enumerate(body.members)]


@router.get("", response_model=list[LinkGroupOut])
async def list_groups(figures: bool = True, device_id: int | None = None,
                      db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    groups = (await db.execute(select(LinkGroup).order_by(LinkGroup.name))).scalars().all()
    scope = await allowed_device_ids(db, user)
    out = []
    for g in groups:
        ids = {m.device_id for m in g.members}
        if scope is not None and not ids <= scope:
            continue
        if device_id is not None and device_id not in ids:
            continue
        out.append(await _out(db, g, figures=figures))
    return out


@router.get("/interfaces")
async def device_interfaces(device_id: int, db: AsyncSession = Depends(get_db),
                            user: User = Depends(get_current_user)):
    """Interfaces of a device seen in the last day, with their state, for the member picker."""
    await ensure_device_access(db, user, device_id)
    rows = (await db.execute(text("""
        SELECT DISTINCT labels->>'interface' AS name FROM metric_rollups_5m
        WHERE device_id = :d AND metric_name = 'if_oper_status'
          AND bucket > now() - interval '1 day' AND labels ? 'interface'
        UNION
        SELECT DISTINCT interface FROM interface_state_changes WHERE device_id = :d
    """), {"d": device_id})).scalars().all()
    states = dict((await db.execute(text("""
        SELECT DISTINCT ON (interface) interface, state FROM interface_state_changes
        WHERE device_id = :d ORDER BY interface, changed_at DESC
    """), {"d": device_id})).all())
    return [{"interface": n, "state": states.get(n)} for n in sorted(r for r in rows if r)]


@router.get("/{group_id}", response_model=LinkGroupOut)
async def get_group(group_id: int, start: datetime | None = None, end: datetime | None = None,
                    db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    g = await db.get(LinkGroup, group_id)
    if g is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Link group not found")
    for m in g.members:
        await ensure_device_access(db, user, m.device_id)
    if (start is None) != (end is None):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Give both start and end")
    if start is not None and (end <= start or (end - start).days > 400):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail="Choose a range of up to 400 days")
    return await _out(db, g, start, min(end, _now()) if end else None)


@router.post("", response_model=LinkGroupOut, status_code=status.HTTP_201_CREATED)
async def create_group(body: LinkGroupIn, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(OPERATIONS_ROLES))):
    await _check_members(db, user, body)
    if (await db.execute(select(LinkGroup.id).where(LinkGroup.name == body.name))).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A link group with that name exists")
    g = LinkGroup(**body.model_dump(exclude={"members"}), created_by=user.id)
    g.members = _members(body)
    db.add(g)
    await db.commit()
    await db.refresh(g)
    return await _out(db, g)


@router.put("/{group_id}", response_model=LinkGroupOut)
async def update_group(group_id: int, body: LinkGroupIn, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(OPERATIONS_ROLES))):
    g = await db.get(LinkGroup, group_id)
    if g is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Link group not found")
    await ensure_can_change(db, user, *{m.device_id for m in g.members})
    await _check_members(db, user, body)
    clash = (await db.execute(select(LinkGroup.id).where(
        LinkGroup.name == body.name, LinkGroup.id != group_id))).scalar_one_or_none()
    if clash:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A link group with that name exists")
    for k, v in body.model_dump(exclude={"members"}).items():
        setattr(g, k, v)
    existing = {(m.device_id, m.interface): m for m in g.members}
    keep = []
    for i, m in enumerate(body.members):
        row = existing.get((m.device_id, m.interface)) or LinkGroupMember(
            device_id=m.device_id, interface=m.interface)
        for k, v in m.model_dump().items():
            setattr(row, k, v)
        row.position = i
        keep.append(row)
    g.members = keep
    await db.commit()
    await db.refresh(g)
    return await _out(db, g)


@router.delete("/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_group(group_id: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(OPERATIONS_ROLES))):
    g = await db.get(LinkGroup, group_id)
    if g is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Link group not found")
    await ensure_can_change(db, user, *{m.device_id for m in g.members})
    await db.delete(g)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

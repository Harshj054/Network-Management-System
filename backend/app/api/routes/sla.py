"""SLA targets API (Task 3.2, RFP #6).

Definitions are contractual, so only administrators write them. Everyone
who can see a device can see its standing.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.alarms.catalog import CATALOG
from app.alarms.pipeline import _load_scopes
from app.api.deps import get_current_user, require_role
from app.core.access import allowed_device_ids, ensure_device_access
from app.core.database import get_db
from app.models.device import Device
from app.models.sla import SlaDefinition, SlaPerformanceTarget, SlaStatus
from app.models.subnet_group import SubnetBranch, SubnetGroup
from app.models.user import User
from app.schemas.sla import SlaIn, SlaOut, StandingOut
from app.sla import service
from app.sla.calendar import period_bounds, previous_period

router = APIRouter(prefix="/sla", tags=["sla"])
ADMIN = ["admin"]


def _now():
    return datetime.now(timezone.utc)


def _label(target: str) -> str:
    if target == "availability":
        return "Availability"
    e = CATALOG.get(target)
    return e.label if e else target


async def _scope_label(db, t: str, sid: int | None) -> str:
    if t == "all":
        return "All devices"
    if t == "critical":
        return "Critical devices"
    model = {"group": SubnetGroup, "branch": SubnetBranch, "device": Device}[t]
    obj = await db.get(model, sid)
    if obj is None:
        return f"{t} #{sid} (deleted)"
    name = obj.label if t == "device" else obj.name
    return f"{t.title()}: {name}"


async def _check(db, body: SlaIn) -> None:
    model = {"group": SubnetGroup, "branch": SubnetBranch, "device": Device}.get(body.scope_type)
    if model is not None and await db.get(model, body.scope_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"{body.scope_type.title()} not found")


def _period(defn, which: str):
    now = _now()
    return previous_period(defn.period, now) if which == "previous" else period_bounds(defn.period, now)


async def _out(db, defn: SlaDefinition, which: str = "current") -> SlaOut:
    o = SlaOut.model_validate(defn)
    o.scope_label = await _scope_label(db, defn.scope_type, defn.scope_id)
    ps, _ = _period(defn, which)
    rows = (await db.execute(select(SlaStatus).where(
        SlaStatus.sla_id == defn.id, SlaStatus.period_start == ps,
        SlaStatus.device_id.is_(None)))).scalars().all()
    o.summary = []
    for r in rows:
        s = StandingOut.model_validate(r)
        s.target_label = _label(r.target)
        o.summary.append(s)
    o.summary.sort(key=lambda s: (s.target != "availability", s.target))
    return o


@router.get("/catalog")
async def catalog(_: User = Depends(get_current_user)):
    return {"metrics": [{"metric": e.metric, "label": e.label, "unit": e.unit,
                         "polarity_hint": e.polarity_hint} for e in CATALOG.values()]}


@router.get("", response_model=list[SlaOut])
async def list_slas(period: str = Query("current", pattern="^(current|previous)$"),
                    db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    defs = (await db.execute(select(SlaDefinition).order_by(SlaDefinition.name))).scalars().all()
    return [await _out(db, d, period) for d in defs]


@router.get("/device/{device_id}")
async def device_slas(device_id: int, db: AsyncSession = Depends(get_db),
                      user: User = Depends(get_current_user)):
    """Every SLA that applies to a device, with its current standing."""
    await ensure_device_access(db, user, device_id)
    scopes = await _load_scopes(db)
    out = []
    for d in (await db.execute(select(SlaDefinition).order_by(SlaDefinition.name))).scalars().all():
        if device_id not in service.scope_devices(d, scopes):
            continue
        ps, pe = period_bounds(d.period, _now())
        rows = (await db.execute(select(SlaStatus).where(
            SlaStatus.sla_id == d.id, SlaStatus.period_start == ps,
            SlaStatus.device_id == device_id))).scalars().all()
        standings = []
        for r in rows:
            s = StandingOut.model_validate(r)
            s.target_label = _label(r.target)
            standings.append(s)
        out.append({"id": d.id, "name": d.name, "enabled": d.enabled, "period": d.period,
                    "calendar": d.calendar, "period_start": ps, "period_end": pe,
                    "standings": sorted(standings, key=lambda s: s.target != "availability")})
    return out


@router.get("/{sla_id}", response_model=SlaOut)
async def get_sla(sla_id: int, period: str = Query("current", pattern="^(current|previous)$"),
                  db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    d = await db.get(SlaDefinition, sla_id)
    if d is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="SLA not found")
    return await _out(db, d, period)


@router.get("/{sla_id}/status", response_model=list[StandingOut])
async def sla_status(sla_id: int, period: str = Query("current", pattern="^(current|previous)$"),
                     target: str | None = None,
                     state: str | None = Query(None, pattern="^(ok|warning|breached|no_data)$"),
                     db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """Per-device standings, worst first."""
    d = await db.get(SlaDefinition, sla_id)
    if d is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="SLA not found")
    ps, _ = _period(d, period)
    stmt = select(SlaStatus, Device).join(Device, Device.id == SlaStatus.device_id).where(
        SlaStatus.sla_id == sla_id, SlaStatus.period_start == ps)
    if target:
        stmt = stmt.where(SlaStatus.target == target)
    if state:
        stmt = stmt.where(SlaStatus.state == state)
    scope = await allowed_device_ids(db, user)
    order = {"breached": 0, "warning": 1, "ok": 2, "no_data": 3}
    out = []
    for r, dev in (await db.execute(stmt)).all():
        if scope is not None and dev.id not in scope:
            continue
        s = StandingOut.model_validate(r)
        s.device_label, s.ip_address, s.target_label = dev.label, dev.ip_address, _label(r.target)
        out.append(s)
    out.sort(key=lambda s: (order[s.state], -(s.budget_used_pct or 0)))
    return out


@router.post("", response_model=SlaOut, status_code=status.HTTP_201_CREATED)
async def create_sla(body: SlaIn, db: AsyncSession = Depends(get_db),
                     user: User = Depends(require_role(ADMIN))):
    await _check(db, body)
    if (await db.execute(select(SlaDefinition.id).where(
            SlaDefinition.name == body.name))).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="An SLA with that name exists")
    d = SlaDefinition(**body.model_dump(exclude={"targets"}), created_by=user.id)
    d.targets = [SlaPerformanceTarget(**t.model_dump()) for t in body.targets]
    db.add(d)
    await db.commit()
    await db.refresh(d)
    return await _out(db, d)


@router.put("/{sla_id}", response_model=SlaOut)
async def update_sla(sla_id: int, body: SlaIn, db: AsyncSession = Depends(get_db),
                     _: User = Depends(require_role(ADMIN))):
    d = await db.get(SlaDefinition, sla_id)
    if d is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="SLA not found")
    await _check(db, body)
    clash = (await db.execute(select(SlaDefinition.id).where(
        SlaDefinition.name == body.name, SlaDefinition.id != sla_id))).scalar_one_or_none()
    if clash:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="An SLA with that name exists")
    for k, v in body.model_dump(exclude={"targets"}).items():
        setattr(d, k, v)
    by_metric = {t.metric_name: t for t in d.targets}
    keep = []
    for t in body.targets:
        row = by_metric.get(t.metric_name) or SlaPerformanceTarget(metric_name=t.metric_name)
        for k, v in t.model_dump().items():
            setattr(row, k, v)
        keep.append(row)
    d.targets = keep
    # Standings of the open period describe the old definition.
    ps, _ = period_bounds(d.period, _now())
    await db.execute(SlaStatus.__table__.delete().where(SlaStatus.sla_id == sla_id,
                                                        SlaStatus.period_start >= ps))
    await db.commit()
    await db.refresh(d)
    return await _out(db, d)


@router.delete("/{sla_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_sla(sla_id: int, db: AsyncSession = Depends(get_db),
                     _: User = Depends(require_role(ADMIN))):
    d = await db.get(SlaDefinition, sla_id)
    if d is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="SLA not found")
    await db.delete(d)
    await db.commit()
    # Its open alarms are cleared on the next evaluation ("no longer applies").
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{sla_id}/evaluate")
async def evaluate_now(sla_id: int, db: AsyncSession = Depends(get_db),
                       _: User = Depends(require_role(ADMIN))):
    """Evaluate one SLA now rather than at the next run (after an edit)."""
    if await db.get(SlaDefinition, sla_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="SLA not found")
    redis = await _redis()
    try:
        stats = await service.evaluate_all(now=_now(), redis=redis, only=sla_id)
    finally:
        if redis is not None:
            await redis.aclose()
    return stats


async def _redis():
    try:
        import redis.asyncio as aioredis
        from app.core.config import settings
        return aioredis.from_url(settings.REDIS_URL)
    except Exception:
        return None

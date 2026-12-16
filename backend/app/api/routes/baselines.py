"""Statistical (sigma) thresholds API (Task 4.2, RFP #7)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.alarms import baseline
from app.api.deps import get_current_user, require_role
from app.api.scope_labels import check_scope, redis_client, scope_label
from app.core.access import ensure_device_access
from app.core.database import get_db
from app.models.active_alert import ActiveAlert
from app.models.baseline import BaselineProfile, MetricBaseline
from app.models.user import User
from app.schemas.baseline import BaselineProfileIn, BaselineProfileOut

router = APIRouter(prefix="/baselines", tags=["baselines"])
ADMIN = ["admin"]


def _now():
    return datetime.now(timezone.utc)


async def _out(db, p: BaselineProfile) -> BaselineProfileOut:
    o = BaselineProfileOut.model_validate(p)
    o.scope_label = await scope_label(db, p.scope_type, p.scope_id)
    o.series = (await db.execute(select(func.count(func.distinct(
        func.concat(MetricBaseline.device_id, ":", MetricBaseline.label_hash)))).where(
        MetricBaseline.profile_id == p.id))).scalar_one()
    o.firing = (await db.execute(select(func.count()).where(
        ActiveAlert.source == "baseline", ActiveAlert.resolved_at.is_(None),
        ActiveAlert.dedup_key.like(f"baseline:%:baseline:{p.id}:%")))).scalar_one()
    return o


async def _get(db, pid: int) -> BaselineProfile:
    p = await db.get(BaselineProfile, pid)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Sigma profile not found")
    return p


async def _unique(db, name, pid=None):
    q = select(BaselineProfile.id).where(BaselineProfile.name == name)
    if pid is not None:
        q = q.where(BaselineProfile.id != pid)
    if (await db.execute(q)).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A profile with that name exists")


@router.get("", response_model=list[BaselineProfileOut])
async def list_profiles(db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    rows = (await db.execute(select(BaselineProfile).order_by(BaselineProfile.name))).scalars().all()
    return [await _out(db, p) for p in rows]


@router.get("/band")
async def band(device_id: int, metric_name: str, label_hash: str = "",
               hours: int = Query(24, ge=1, le=24 * 31), profile_id: int | None = None,
               db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    """The baseline band for one series, to draw on its chart (null if none)."""
    await ensure_device_access(db, user, device_id)
    end = _now()
    return await baseline.band(db, device_id=device_id, metric_name=metric_name,
                               label_hash=label_hash, start=end - timedelta(hours=hours),
                               end=end, profile_id=profile_id)


@router.get("/device/{device_id}")
async def device_series(device_id: int, db: AsyncSession = Depends(get_db),
                        user: User = Depends(get_current_user)):
    """Which of this device's series have a baseline (metric, labels, profile)."""
    await ensure_device_access(db, user, device_id)
    rows = (await db.execute(text("""
        SELECT DISTINCT b.profile_id, p.name, b.metric_name, b.label_hash, b.labels
        FROM metric_baselines b JOIN baseline_profiles p ON p.id = b.profile_id
        WHERE b.device_id = :d ORDER BY b.metric_name, b.label_hash"""), {"d": device_id})).all()
    return [{"profile_id": r[0], "profile": r[1], "metric_name": r[2], "label_hash": r[3],
             "labels": r[4]} for r in rows]


@router.get("/{pid}", response_model=BaselineProfileOut)
async def get_profile(pid: int, db: AsyncSession = Depends(get_db),
                      _: User = Depends(get_current_user)):
    return await _out(db, await _get(db, pid))


@router.get("/{pid}/series")
async def profile_series(pid: int, limit: int = Query(200, ge=1, le=2000),
                         db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    """Each series' baseline for the current slot, with its latest value."""
    p = await _get(db, pid)
    now = _now()
    readings = await baseline.readings(db, p, now)
    names = dict((await db.execute(text(
        "SELECT id, coalesce(display_name, hostname, ip_address) FROM devices"))).all())
    out = []
    for r in sorted(readings, key=lambda r: -abs((r.value - r.mean) / baseline.effective_sd(
            p, r.stddev)))[:limit]:
        sd = baseline.effective_sd(p, r.stddev)
        out.append({"device_id": r.device_id, "device": names.get(r.device_id),
                    "labels": r.labels, "label_hash": r.label_hash, "value": r.value,
                    "mean": r.mean, "stddev": r.stddev, "z": (r.value - r.mean) / sd,
                    "verdict": baseline.judge(p, r.value, r.mean, r.stddev, False)})
    return {"slot": baseline.slot_text(baseline.slot_of(now, p.method)), "series": out}


@router.post("", response_model=BaselineProfileOut, status_code=status.HTTP_201_CREATED)
async def create_profile(body: BaselineProfileIn, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require_role(ADMIN))):
    await check_scope(db, body.scope_type, body.scope_id)
    await _unique(db, body.name)
    p = BaselineProfile(**body.model_dump(), created_by=user.id)
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return await _out(db, p)


@router.put("/{pid}", response_model=BaselineProfileOut)
async def update_profile(pid: int, body: BaselineProfileIn, db: AsyncSession = Depends(get_db),
                         _: User = Depends(require_role(ADMIN))):
    p = await _get(db, pid)
    await check_scope(db, body.scope_type, body.scope_id)
    await _unique(db, body.name, pid)
    data_keys = ("metric_name", "scope_type", "scope_id", "target_pattern", "method",
                 "resolution", "lookback_days", "min_samples")
    before = {k: getattr(p, k) for k in data_keys}
    was_enabled = p.enabled
    for k, v in body.model_dump().items():
        setattr(p, k, v)
    if before != {k: getattr(p, k) for k in data_keys}:
        p.last_computed_at = None            # rebuild the baselines on the next run
        await db.execute(MetricBaseline.__table__.delete().where(
            MetricBaseline.profile_id == pid))
    if was_enabled and not p.enabled or before["metric_name"] != p.metric_name:
        redis = await redis_client()
        try:
            await baseline.retire(db, pid, redis=redis)
        finally:
            if redis is not None:
                await redis.aclose()
    p.last_evaluated_at = None
    await db.commit()
    await db.refresh(p)
    return await _out(db, p)


@router.delete("/{pid}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile(pid: int, db: AsyncSession = Depends(get_db),
                         _: User = Depends(require_role(ADMIN))):
    p = await _get(db, pid)
    redis = await redis_client()
    try:
        await baseline.retire(db, pid, redis=redis)
    finally:
        if redis is not None:
            await redis.aclose()
    await db.delete(p)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{pid}/recompute")
async def recompute(pid: int, db: AsyncSession = Depends(get_db),
                    _: User = Depends(require_role(ADMIN))):
    """Rebuild the cached baselines now and evaluate once."""
    p = await _get(db, pid)
    p.last_computed_at = None
    p.last_evaluated_at = None
    await db.commit()
    redis = await redis_client()
    try:
        stats = await baseline.run_due(redis=redis, only=pid)
    finally:
        if redis is not None:
            await redis.aclose()
    await db.refresh(p)
    return {**stats, "series": (await _out(db, p)).series}

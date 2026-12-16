"""Rule engine API (Task 4.1, RFP #12 a–g).

Rules can cover the whole estate, so only administrators write them.
Operators and auditors can read rules, their live state and previews.
"""
from __future__ import annotations

from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, require_role
from app.api.scope_labels import check_scope, redis_client, scope_label
from app.core.database import get_db
from app.models.device import Device
from app.models.rule_engine import Rule, RuleState
from app.models.user import User
from app.rules import condition as C
from app.rules import engine
from app.schemas.rules import RuleIn, RuleOut, RulePreviewIn, RuleStateOut

router = APIRouter(prefix="/rules", tags=["rules"])
ADMIN = ["admin"]


async def _out(db, r: Rule) -> RuleOut:
    o = RuleOut.model_validate(r)
    o.scope_label = await scope_label(db, r.scope_type, r.scope_id)
    try:
        o.condition_text = C.describe(C.validate(r.condition))
    except C.ConditionError as e:
        o.condition_text = f"invalid: {e}"
    o.mapped_severity = C.SEVERITY_MAP[r.severity].value
    o.firing = (await db.execute(select(func.count()).where(
        RuleState.rule_id == r.id, RuleState.firing.is_(True)))).scalar_one()
    return o


async def _get(db, rule_id: int) -> Rule:
    r = await db.get(Rule, rule_id)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Rule not found")
    return r


@router.get("/catalog")
async def catalog(db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    """What the builder offers: device fields, operators, metrics seen lately."""
    metrics = (await db.execute(text(
        "SELECT DISTINCT metric_name FROM metric_rollups_1h "
        "WHERE bucket > now() - interval '2 days' ORDER BY 1"))).scalars().all()
    vendors = (await db.execute(select(func.distinct(Device.vendor)).where(
        Device.vendor.isnot(None)))).scalars().all()
    types = (await db.execute(select(func.distinct(Device.device_type)).where(
        Device.device_type.isnot(None)))).scalars().all()
    return {
        "metrics": metrics, "aggregates": list(C.AGGREGATES), "ops": list(C.OPS),
        "combines": list(C.COMBINES), "device_fields": list(C.DEVICE_FIELDS),
        "filter_ops": list(C.FILTER_OPS), "placeholders": list(C.PLACEHOLDERS) + ["condition"],
        "severity_map": {k: v.value for k, v in C.SEVERITY_MAP.items()},
        "vendors": sorted(v for v in vendors if v), "device_types": sorted(t for t in types if t),
        "alarm_sources": ["threshold", "availability", "syslog", "trap", "rule", "baseline",
                          "event", "sla", "link"],
        "default_raise": C.DEFAULT_RAISE, "default_clear": C.DEFAULT_CLEAR,
    }


@router.get("", response_model=list[RuleOut])
async def list_rules(db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    rows = (await db.execute(select(Rule).order_by(Rule.name))).scalars().all()
    return [await _out(db, r) for r in rows]


@router.post("/preview")
async def preview(body: RulePreviewIn, db: AsyncSession = Depends(get_db),
                  _: User = Depends(get_current_user)):
    """Which devices and objects the rule would match, and which breach now."""
    await check_scope(db, body.scope_type, body.scope_id)
    rule = SimpleNamespace(id=0, **body.model_dump())
    return await engine.preview(db, rule)


@router.get("/{rule_id}", response_model=RuleOut)
async def get_rule(rule_id: int, db: AsyncSession = Depends(get_db),
                   _: User = Depends(get_current_user)):
    return await _out(db, await _get(db, rule_id))


@router.get("/{rule_id}/state", response_model=list[RuleStateOut])
async def rule_state(rule_id: int, db: AsyncSession = Depends(get_db),
                     _: User = Depends(get_current_user)):
    await _get(db, rule_id)
    rows = (await db.execute(select(RuleState).where(RuleState.rule_id == rule_id).order_by(
        RuleState.firing.desc(), RuleState.object_key).limit(1000))).scalars().all()
    ids = {r.device_id for r in rows if r.device_id}
    devs = {d.id: d for d in (await db.execute(select(Device).where(
        Device.id.in_(ids or {-1})))).scalars().all()}
    out = []
    for r in rows:
        lv = r.last_value or {}
        out.append(RuleStateOut(object_key=r.object_key, device_id=r.device_id,
                                device_label=devs[r.device_id].label if r.device_id in devs
                                else None, labels=lv.get("labels") or {},
                                value=lv.get("value"), history=r.history, firing=r.firing,
                                updated_at=r.updated_at))
    return out


async def _unique(db, name: str, rule_id: int | None = None):
    q = select(Rule.id).where(Rule.name == name)
    if rule_id is not None:
        q = q.where(Rule.id != rule_id)
    if (await db.execute(q)).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A rule with that name exists")


@router.post("", response_model=RuleOut, status_code=status.HTTP_201_CREATED)
async def create_rule(body: RuleIn, db: AsyncSession = Depends(get_db),
                      user: User = Depends(require_role(ADMIN))):
    await check_scope(db, body.scope_type, body.scope_id)
    await _unique(db, body.name)
    r = Rule(**body.model_dump(), created_by=user.id)
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return await _out(db, r)


@router.put("/{rule_id}", response_model=RuleOut)
async def update_rule(rule_id: int, body: RuleIn, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
    r = await _get(db, rule_id)
    await check_scope(db, body.scope_type, body.scope_id)
    await _unique(db, body.name, rule_id)
    before = (r.scope_type, r.scope_id, r.device_filter, r.condition, r.repeat_n, r.repeat_m,
              r.severity, r.enabled)
    for k, v in body.model_dump().items():
        setattr(r, k, v)
    after = (r.scope_type, r.scope_id, r.device_filter, r.condition, r.repeat_n, r.repeat_m,
             r.severity, r.enabled)
    if before != after:
        # What it means to fire changed: close what it holds and count afresh.
        redis = await redis_client()
        try:
            await engine.retire(db, rule_id, redis=redis, message="Rule changed")
        finally:
            if redis is not None:
                await redis.aclose()
        r.last_run_at = None
    await db.commit()
    await db.refresh(r)
    return await _out(db, r)


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(rule_id: int, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
    r = await _get(db, rule_id)
    redis = await redis_client()
    try:
        await engine.retire(db, rule_id, redis=redis, message="Rule deleted")
    finally:
        if redis is not None:
            await redis.aclose()
    await db.delete(r)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{rule_id}/evaluate")
async def evaluate_now(rule_id: int, db: AsyncSession = Depends(get_db),
                       _: User = Depends(require_role(ADMIN))):
    await _get(db, rule_id)
    redis = await redis_client()
    try:
        return await engine.run_due(redis=redis, only=rule_id)
    finally:
        if redis is not None:
            await redis.aclose()

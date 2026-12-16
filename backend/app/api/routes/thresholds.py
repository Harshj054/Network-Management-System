"""Threshold profiles and where they apply (Task 2.2, RFP #5, #8, #11).

Who may change what, as with polling settings: the profile library and the
estate, critical, group and branch bindings are admin-only; operators may
override devices, and single interfaces or mounts of devices, they are
allowed to change. Every write tells the poller (Redis `alarm_config`), which
also reloads every five minutes regardless.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.alarms import thresholds as th
from app.alarms.catalog import CATALOG, TARGET_KINDS
from app.alarms.pipeline import notify_config_changed
from app.alarms.threshold_eval import dedup_key_for, simulate
from app.api.deps import OPERATIONS_ROLES, require_role
from app.collection.loaders import device_scope
from app.core.access import allowed_device_ids, ensure_can_change, ensure_device_access
from app.core.database import get_db
from app.models.active_alert import ActiveAlert
from app.models.device import Device
from app.models.subnet_group import SubnetBranch, SubnetGroup
from app.models.threshold import ThresholdBinding, ThresholdLevel, ThresholdProfile
from app.models.user import User
from app.schemas.threshold import (
    BindingIn, BindingOut, BulkBindingIn, PreviewIn, ProfileIn, ProfileOut,
)

router = APIRouter(prefix="/thresholds", tags=["thresholds"])
ADMIN = ["admin"]


# ── Catalog ─────────────────────────────────────────────────────────────────

@router.get("/catalog")
async def catalog(_: User = Depends(require_role(OPERATIONS_ROLES))):
    return {
        "metrics": [e.to_dict() for e in CATALOG.values()],
        "placeholders": list(th.PLACEHOLDERS),
        "target_kinds": list(TARGET_KINDS),
    }


# ── Profiles ────────────────────────────────────────────────────────────────

async def _usage(db: AsyncSession) -> dict[int, int]:
    rows = await db.execute(select(ThresholdBinding.profile_id, func.count())
                            .where(ThresholdBinding.profile_id.is_not(None))
                            .group_by(ThresholdBinding.profile_id))
    return dict(rows.all())


def _profile_out(p: ThresholdProfile, used_by: int) -> ProfileOut:
    out = ProfileOut.model_validate(p)
    out.levels.sort(key=lambda l: -th.Severity.parse(l.severity).rank)
    out.used_by = used_by
    out.unit = CATALOG[p.metric_name].unit if p.metric_name in CATALOG else None
    return out


def _set_levels(profile: ThresholdProfile, levels) -> None:
    profile.levels.clear()
    for l in levels:
        profile.levels.append(ThresholdLevel(severity=l.severity, set_value=l.set_value,
                                             reset_value=l.reset_value))


@router.get("/profiles", response_model=list[ProfileOut])
async def list_profiles(metric_name: str | None = Query(None), db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(OPERATIONS_ROLES))):
    stmt = select(ThresholdProfile).order_by(ThresholdProfile.metric_name, ThresholdProfile.name)
    if metric_name:
        stmt = stmt.where(ThresholdProfile.metric_name == metric_name)
    usage = await _usage(db)
    return [_profile_out(p, usage.get(p.id, 0)) for p in (await db.execute(stmt)).scalars().all()]


@router.get("/profiles/{profile_id}", response_model=ProfileOut)
async def get_profile(profile_id: int, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(OPERATIONS_ROLES))):
    p = await db.get(ThresholdProfile, profile_id)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profile not found")
    return _profile_out(p, (await _usage(db)).get(p.id, 0))


@router.post("/profiles", response_model=ProfileOut, status_code=status.HTTP_201_CREATED)
async def create_profile(body: ProfileIn, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require_role(ADMIN))):
    p = ThresholdProfile(name=body.name.strip(), description=body.description,
                         metric_name=body.metric_name, polarity=body.polarity,
                         set_message=body.set_message, reset_message=body.reset_message,
                         enabled=body.enabled, created_by=user.id)
    p.levels = []
    _set_levels(p, body.levels)
    db.add(p)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"A profile named “{body.name}” already exists")
    await db.refresh(p)
    return _profile_out(p, 0)


@router.put("/profiles/{profile_id}", response_model=ProfileOut)
async def update_profile(profile_id: int, body: ProfileIn, db: AsyncSession = Depends(get_db),
                         _: User = Depends(require_role(ADMIN))):
    p = await db.get(ThresholdProfile, profile_id)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profile not found")
    used = (await _usage(db)).get(p.id, 0)
    if body.metric_name != p.metric_name and used:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            detail="This profile is in use; its metric cannot change. "
                                   "Create a new profile instead.")
    p.name = body.name.strip()
    p.description = body.description
    p.metric_name = body.metric_name
    p.polarity = body.polarity
    p.set_message = body.set_message
    p.reset_message = body.reset_message
    p.enabled = body.enabled
    _set_levels(p, body.levels)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"A profile named “{body.name}” already exists")
    await db.refresh(p)
    await notify_config_changed()
    return _profile_out(p, used)


@router.delete("/profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile(profile_id: int, db: AsyncSession = Depends(get_db),
                         _: User = Depends(require_role(ADMIN))):
    p = await db.get(ThresholdProfile, profile_id)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profile not found")
    users = (await db.execute(select(ThresholdBinding)
                              .where(ThresholdBinding.profile_id == profile_id))).scalars().all()
    if users:
        names = await _binding_labels(db, users)
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "message": f"“{p.name}” is still applied in {len(users)} "
                       f"place{'s' if len(users) != 1 else ''}. Change those first.",
            "used_by": names[:50],
        })
    await db.delete(p)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Bindings ────────────────────────────────────────────────────────────────

async def _check_scope(db: AsyncSession, user: User, scope_type: str, scope_id: int | None) -> None:
    if scope_type == "device":
        if user.role not in OPERATIONS_ROLES:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Not allowed")
        if await db.get(Device, scope_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
        await ensure_can_change(db, user, scope_id)
        return
    if user.role != "admin" or user.restricted:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            detail="Only an administrator can change estate, group or branch thresholds")
    model = {"group": SubnetGroup, "branch": SubnetBranch}.get(scope_type)
    if model is not None and await db.get(model, scope_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"{scope_type.title()} not found")


async def _check_profile(db: AsyncSession, profile_id: int | None, metric: str) -> None:
    if profile_id is None:
        return
    p = await db.get(ThresholdProfile, profile_id)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profile not found")
    if p.metric_name != metric:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail=f"“{p.name}” is a {CATALOG[p.metric_name].label if p.metric_name in CATALOG else p.metric_name} "
                                   f"profile, not {CATALOG[metric].label}")


def _key_filter(stmt, metric, scope_type, scope_id, target):
    stmt = stmt.where(ThresholdBinding.metric_name == metric, ThresholdBinding.scope_type == scope_type)
    stmt = stmt.where(ThresholdBinding.scope_id.is_(None) if scope_id is None
                      else ThresholdBinding.scope_id == scope_id)
    return stmt.where(ThresholdBinding.target.is_(None) if target is None
                      else ThresholdBinding.target == target)


async def _upsert(db: AsyncSession, user: User, body: BindingIn) -> tuple[ThresholdBinding, bool]:
    existing = (await db.execute(_key_filter(select(ThresholdBinding), body.metric_name,
                                             body.scope_type, body.scope_id, body.target))
                ).scalar_one_or_none()
    created = existing is None
    b = existing or ThresholdBinding(scope_type=body.scope_type, scope_id=body.scope_id,
                                     target=body.target, metric_name=body.metric_name,
                                     created_by=user.id)
    b.mode = body.mode
    b.profile_id = body.profile_id if body.mode == "apply" else None
    if created:
        db.add(b)
    return b, created


async def _binding_out(db: AsyncSession, rows) -> list[BindingOut]:
    labels = await _binding_labels(db, rows, with_metric=False)
    out = []
    for b, label in zip(rows, labels):
        o = BindingOut.model_validate(b)
        o.profile_name = b.profile.name if b.profile else None
        o.scope_label = label
        out.append(o)
    return out


@router.get("/bindings", response_model=list[BindingOut])
async def list_bindings(
    scope_type: str | None = Query(None),
    scope_id: int | None = Query(None),
    metric_name: str | None = Query(None),
    profile_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    stmt = select(ThresholdBinding).order_by(ThresholdBinding.metric_name, ThresholdBinding.scope_type,
                                             ThresholdBinding.scope_id, ThresholdBinding.target)
    if scope_type:
        stmt = stmt.where(ThresholdBinding.scope_type == scope_type)
    if scope_id is not None:
        stmt = stmt.where(ThresholdBinding.scope_id == scope_id)
    if metric_name:
        stmt = stmt.where(ThresholdBinding.metric_name == metric_name)
    if profile_id is not None:
        stmt = stmt.where(ThresholdBinding.profile_id == profile_id)
    rows = (await db.execute(stmt)).scalars().all()
    scope = await allowed_device_ids(db, user)
    if scope is not None:
        rows = [r for r in rows if r.scope_type != "device" or r.scope_id in scope]
    return await _binding_out(db, rows)


@router.post("/bindings", response_model=BindingOut)
async def save_binding(body: BindingIn, response: Response, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(OPERATIONS_ROLES))):
    """Create, or replace the binding already on the same metric, scope and target."""
    await _check_scope(db, user, body.scope_type, body.scope_id)
    await _check_profile(db, body.profile_id, body.metric_name)
    b, created = await _upsert(db, user, body)
    await db.commit()
    await db.refresh(b)
    await notify_config_changed()
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return (await _binding_out(db, [b]))[0]


@router.put("/bindings/{binding_id}", response_model=BindingOut)
async def update_binding(binding_id: int, body: BindingIn, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require_role(OPERATIONS_ROLES))):
    b = await db.get(ThresholdBinding, binding_id)
    if b is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Threshold setting not found")
    if (body.metric_name, body.scope_type, body.scope_id, body.target) != (
            b.metric_name, b.scope_type, b.scope_id, b.target):
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail="Metric, scope and target cannot change; delete and recreate")
    await _check_scope(db, user, b.scope_type, b.scope_id)
    await _check_profile(db, body.profile_id, body.metric_name)
    b.mode = body.mode
    b.profile_id = body.profile_id if body.mode == "apply" else None
    await db.commit()
    await db.refresh(b)
    await notify_config_changed()
    return (await _binding_out(db, [b]))[0]


@router.delete("/bindings/{binding_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_binding(binding_id: int, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require_role(OPERATIONS_ROLES))):
    """Back to inherited."""
    b = await db.get(ThresholdBinding, binding_id)
    if b is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Threshold setting not found")
    await _check_scope(db, user, b.scope_type, b.scope_id)
    await db.delete(b)
    await db.commit()
    await notify_config_changed()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/bindings/bulk")
async def bulk_bindings(body: BulkBindingIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(OPERATIONS_ROLES))):
    """One profile, Don't alarm, or back-to-inherited for many devices, or
    many interfaces or mounts of them."""
    for device_id in set(body.device_ids):
        await _check_scope(db, user, "device", device_id)
    if not body.reset:
        await _check_profile(db, body.profile_id, body.metric_name)
    targets = body.targets or [None]
    changed = 0
    for device_id in dict.fromkeys(body.device_ids):
        for target in targets:
            if body.reset:
                result = await db.execute(_key_filter(delete(ThresholdBinding), body.metric_name,
                                                      "device", device_id, target))
                changed += result.rowcount or 0
                continue
            await _upsert(db, user, BindingIn(
                scope_type="device", scope_id=device_id, target=target,
                metric_name=body.metric_name, mode=body.mode, profile_id=body.profile_id))
            changed += 1
    await db.commit()
    await notify_config_changed()
    return {"changed": changed}


# ── Effective ───────────────────────────────────────────────────────────────

async def _load_index(db: AsyncSession) -> th.ThresholdIndex:
    profiles = (await db.execute(select(ThresholdProfile))).scalars().all()
    bindings = (await db.execute(select(ThresholdBinding))).scalars().all()
    return th.ThresholdIndex.build([th.BindingDef.from_row(b) for b in bindings],
                                   [th.ProfileDef.from_row(p) for p in profiles])


async def _scope_names(db: AsyncSession) -> dict[tuple[str, int], str]:
    groups = dict((await db.execute(select(SubnetGroup.id, SubnetGroup.name))).all())
    branches = dict((await db.execute(select(SubnetBranch.id, SubnetBranch.name))).all())
    out = {("group", k): f"Group: {v}" for k, v in groups.items()}
    out.update({("branch", k): f"Branch: {v}" for k, v in branches.items()})
    return out


def _source(eff: th.Effective, names: dict, kind: str | None) -> dict | None:
    b = eff.binding
    if b is None:
        return None
    if b.scope_type == "device":
        label = f"This {kind}" if b.target else "This device"
    else:
        label = {"global": "Global", "critical": "Critical devices"}.get(
            b.scope_type, names.get((b.scope_type, b.scope_id), b.scope_type.title()))
    return {"scope_type": b.scope_type, "scope_id": b.scope_id, "target": b.target,
            "label": label, "binding_id": b.id}


def _eff_out(eff: th.Effective, names, kind, own) -> dict:
    p = eff.profile
    return {
        "profile_id": p.id if p else None, "profile_name": p.name if p else None,
        "polarity": p.polarity if p else None,
        "levels": [{"severity": l.severity, "set_value": l.set, "reset_value": l.reset}
                   for l in p.levels] if p else [],
        "active": eff.active, "off_reason": eff.off_reason,
        "source": _source(eff, names, kind),
        "own_binding_id": own.id if own else None,
        "own_mode": own.mode if own else None,
    }


async def _latest_values(db: AsyncSession, device_id: int) -> dict[tuple[str, str], tuple[float, dict]]:
    """The newest value of every catalog series of a device: raw for
    gauges, the 5-minute tier for rates (computed there)."""
    gauges = [m for m, e in CATALOG.items() if not e.live_rate]
    rates = [m for m, e in CATALOG.items() if e.live_rate]
    out = {}
    raw = await db.execute(text("""
        SELECT DISTINCT ON (metric_name, label_hash) metric_name, label_hash, metric_value, labels
        FROM metrics WHERE device_id = :d AND metric_name = ANY(:m)
          AND timestamp > now() - interval '2 hours'
        ORDER BY metric_name, label_hash, timestamp DESC
    """), {"d": device_id, "m": gauges})
    for name, lh, value, labels in raw.all():
        out[(name, lh)] = (value, labels or {})
    tier = await db.execute(text("""
        SELECT DISTINCT ON (metric_name, label_hash) metric_name, label_hash, last, labels
        FROM metric_rollups_5m WHERE device_id = :d AND metric_name = ANY(:m)
          AND bucket > now() - interval '2 hours'
        ORDER BY metric_name, label_hash, bucket DESC
    """), {"d": device_id, "m": rates})
    for name, lh, value, labels in tier.all():
        out[(name, lh)] = (value, labels or {})
    return out


@router.get("/effective")
async def effective(device_id: int = Query(...), db: AsyncSession = Depends(get_db),
                    user: User = Depends(require_role(OPERATIONS_ROLES))):
    """For each threshold metric of a device and each of its interfaces and
    mounts: the profile in force, where it comes from, the alarm state and
    the latest value."""
    from app.alarms.contract import label_hash
    await ensure_device_access(db, user, device_id)
    device = await db.get(Device, device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
    index = await _load_index(db)
    scope = await device_scope(db, device)
    names = await _scope_names(db)
    own = {(k[0], k[3]): b for k, b in index.bindings.items()
           if k[1] == "device" and k[2] == device_id}
    open_rows = (await db.execute(select(ActiveAlert).where(
        ActiveAlert.device_id == device_id, ActiveAlert.source == "threshold",
        ActiveAlert.resolved_at.is_(None)))).scalars().all()
    alarms = {r.dedup_key: r for r in open_rows}
    values = await _latest_values(db, device_id)

    def state_of(metric, labels):
        r = alarms.get(dedup_key_for(device_id, metric, labels))
        return ({"severity": r.severity, "alert_id": r.id, "state": r.state} if r else None)

    metrics = []
    for metric, entry in CATALOG.items():
        device_eff = th.resolve(index, scope, metric, None)
        row = {"metric": metric, "label": entry.label, "unit": entry.unit,
               "label_kind": entry.label_kind, "live_rate": entry.live_rate,
               **_eff_out(device_eff, names, None, own.get((metric, None))),
               "value": None, "alarm": None, "objects": []}
        if entry.label_kind is None:
            v = values.get((metric, ""))
            row["value"] = v[0] if v else None
            row["alarm"] = state_of(metric, {})
        else:
            seen = {}
            for (name, lh), (value, labels) in values.items():
                if name == metric and labels.get(entry.label_kind) is not None:
                    seen[str(labels[entry.label_kind])] = (value, labels)
            if entry.label_kind in TARGET_KINDS:
                for (m, target), b in own.items():
                    if m == metric and target and target not in seen:
                        seen[target] = (None, {entry.label_kind: target})
            for obj in sorted(seen):
                value, labels = seen[obj]
                target = obj if entry.label_kind in TARGET_KINDS else None
                eff = th.resolve(index, scope, metric, target)
                row["objects"].append({
                    "target": obj, "labels": labels, "label_hash": label_hash(labels),
                    **_eff_out(eff, names, entry.label_kind, own.get((metric, target)) if target else None),
                    "value": value, "alarm": state_of(metric, labels),
                })
        metrics.append(row)
    return {"device_id": device_id, "group_id": scope.group_id,
            "branch_chain": list(scope.branch_chain), "is_critical": scope.is_critical,
            "metrics": metrics}


# ── Preview ─────────────────────────────────────────────────────────────────

@router.post("/preview")
async def preview(body: PreviewIn, db: AsyncSession = Depends(get_db),
                  user: User = Depends(require_role(ADMIN))):
    """Run a profile over the last hours of one device's 5-minute averages
    and say where it would have raised, changed and cleared. Not saved."""
    from app.metrics.query import label_hashes_for, series_rows
    await ensure_device_access(db, user, body.device_id)
    if body.profile_id is not None:
        row = await db.get(ThresholdProfile, body.profile_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profile not found")
        profile = th.ProfileDef.from_row(row)
    else:
        p = body.profile
        profile = th.ProfileDef(
            id=0, name=p.name, metric=p.metric_name, polarity=p.polarity,
            levels=tuple(sorted((th.Level(l.severity, l.set_value, l.reset_value) for l in p.levels),
                                key=lambda l: -l.rank)),
            set_message=p.set_message, reset_message=p.reset_message)
    entry = CATALOG[profile.metric]
    hashes = None
    if entry.label_kind:
        if not body.target:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                detail=f"Choose the {entry.label_kind} to preview against")
        hashes = await label_hashes_for(db, body.device_id, entry.label_kind, body.target)
        if not hashes:
            raise HTTPException(status.HTTP_404_NOT_FOUND,
                                detail=f"No data for {entry.label_kind} {body.target}")
    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=body.hours)
    rows = await series_rows(db, "5m", start, end, device_ids=[body.device_id],
                             metric_names=[profile.metric], label_hashes=hashes)
    by_bucket: dict[datetime, list] = {}
    for r in rows:
        by_bucket.setdefault(r.bucket, []).append(r)
    points = []
    for bucket in sorted(by_bucket):
        rs = by_bucket[bucket]
        samples = sum(r.samples for r in rs) or 1
        points.append((bucket, sum(r.avg * r.samples for r in rs) / samples))
    events = simulate(profile, points)
    return {
        "metric": profile.metric, "unit": entry.unit, "polarity": profile.polarity,
        "levels": [{"severity": l.severity, "set_value": l.set, "reset_value": l.reset}
                   for l in profile.levels],
        "points": [{"at": at, "value": v} for at, v in points],
        "events": events,
        "raised": sum(1 for e in events if e["kind"] == "set"),
    }


# ── Helpers ─────────────────────────────────────────────────────────────────

async def _binding_labels(db: AsyncSession, bindings, with_metric: bool = True) -> list[str]:
    names = await _scope_names(db)
    ids = [b.scope_id for b in bindings if b.scope_type == "device"]
    devices = {}
    if ids:
        devices = {d.id: d.label for d in (await db.execute(
            select(Device).where(Device.id.in_(ids)))).scalars().all()}
    out = []
    for b in bindings:
        if b.scope_type == "device":
            name = devices.get(b.scope_id, f"Device #{b.scope_id}")
            name += f" · {b.target}" if b.target else ""
        elif b.scope_type in ("global", "critical"):
            name = "Global" if b.scope_type == "global" else "Critical devices"
        else:
            name = names.get((b.scope_type, b.scope_id), b.scope_type)
        if with_metric:
            label = CATALOG[b.metric_name].label if b.metric_name in CATALOG else b.metric_name
            name = f"{name} ({label})"
        out.append(name)
    return out

"""Polling intervals and schedules (RFP #18, #19).

Profiles are reusable weekly schedules; policies attach an interval or a
profile to the estate, a group, a branch, the critical devices, a device, or
one interface or mount of a device. The poller re-plans within seconds of a
change here (Redis `polling_config`), and every five minutes regardless.

Who may change what: estate-wide, group and branch settings and the profile
library are admin-only; operators may override devices and interfaces they
are allowed to change.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import OPERATIONS_ROLES, require_role
from app.collection.contract import COMPONENTS, TARGET_LABEL, TARGETED_COMPONENTS
from app.collection.limits import all_limits
from app.collection.loaders import branch_chain, device_scope, load_index
from app.collection.policy import (
    DeviceScope, PolicyIndex, PolicyRow, Resolution, evaluate_profile, resolve,
)
from app.collection.scheduler import CONFIG_CHANNEL, SCHEDULER_KEY, STATUS_KEY, profile_def
from app.core.access import allowed_device_ids, ensure_can_change, ensure_device_access
from app.core.config import settings
from app.core.database import get_db
from app.models.device import Device
from app.models.metric import Metric
from app.models.polling import PollingPolicy, PollingProfile, PollingProfileWindow
from app.models.subnet_group import SubnetBranch, SubnetGroup
from app.models.user import User
from app.schemas.polling import (
    BulkPolicyIn, EffectiveOut, LimitsOut, PolicyIn, PolicyOut, ProfileIn, ProfileOut,
    SourceOut,
)

log = logging.getLogger("nms")
router = APIRouter(prefix="/polling", tags=["polling"])

ADMIN = ["admin"]


async def _notify_poller(message: dict | None = None) -> None:
    """Tell the poller to re-plan. Never fails the request: the poller also
    re-plans every five minutes on its own."""
    try:
        client = aioredis.from_url(settings.REDIS_URL)
        try:
            await client.publish(CONFIG_CHANNEL, json.dumps(message or {"type": "config"}))
        finally:
            await client.aclose()
    except Exception as e:
        log.warning("polling: could not notify the poller (%r)", e)


# ── Limits ──────────────────────────────────────────────────────────────────

@router.get("/limits", response_model=list[LimitsOut])
async def list_limits(_: User = Depends(require_role(OPERATIONS_ROLES))):
    return [LimitsOut(component=c, default=l.default, minimum=l.minimum, maximum=l.maximum)
            for c, l in all_limits().items()]


# ── Profiles ────────────────────────────────────────────────────────────────

def _profile_out(p: PollingProfile, used_by: int) -> ProfileOut:
    out = ProfileOut.model_validate(p)
    out.used_by = used_by
    interval, window, boundary = evaluate_profile(profile_def(p), datetime.now(timezone.utc))
    out.now_interval, out.now_window, out.next_change = interval, window, boundary
    return out


async def _usage(db: AsyncSession) -> dict[int, int]:
    rows = await db.execute(
        select(PollingPolicy.profile_id, func.count())
        .where(PollingPolicy.profile_id.is_not(None))
        .group_by(PollingPolicy.profile_id))
    return dict(rows.all())


def _set_windows(profile: PollingProfile, windows) -> None:
    profile.windows.clear()
    for position, w in enumerate(windows):
        profile.windows.append(PollingProfileWindow(
            name=w.name.strip(), days=w.days, start_local=w.start_local,
            end_local=w.end_local, interval_seconds=w.interval_seconds, position=position,
        ))


@router.get("/profiles", response_model=list[ProfileOut])
async def list_profiles(db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(OPERATIONS_ROLES))):
    usage = await _usage(db)
    profiles = (await db.execute(select(PollingProfile).order_by(PollingProfile.name))).scalars().all()
    return [_profile_out(p, usage.get(p.id, 0)) for p in profiles]


@router.post("/profiles", response_model=ProfileOut, status_code=status.HTTP_201_CREATED)
async def create_profile(body: ProfileIn, db: AsyncSession = Depends(get_db),
                         user: User = Depends(require_role(ADMIN))):
    profile = PollingProfile(
        name=body.name.strip(), description=body.description, timezone=body.timezone,
        default_interval_seconds=body.default_interval_seconds, created_by=user.id,
    )
    profile.windows = []
    _set_windows(profile, body.windows)
    db.add(profile)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"A profile named “{body.name}” already exists")
    await db.refresh(profile)
    return _profile_out(profile, 0)


@router.put("/profiles/{profile_id}", response_model=ProfileOut)
async def update_profile(profile_id: int, body: ProfileIn, db: AsyncSession = Depends(get_db),
                         _: User = Depends(require_role(ADMIN))):
    profile = await db.get(PollingProfile, profile_id)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profile not found")
    profile.name = body.name.strip()
    profile.description = body.description
    profile.timezone = body.timezone
    profile.default_interval_seconds = body.default_interval_seconds
    _set_windows(profile, body.windows)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail=f"A profile named “{body.name}” already exists")
    await db.refresh(profile)
    await _notify_poller()
    return _profile_out(profile, (await _usage(db)).get(profile.id, 0))


@router.delete("/profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile(profile_id: int, db: AsyncSession = Depends(get_db),
                         _: User = Depends(require_role(ADMIN))):
    profile = await db.get(PollingProfile, profile_id)
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profile not found")
    users = (await db.execute(
        select(PollingPolicy).where(PollingPolicy.profile_id == profile_id))).scalars().all()
    if users:
        names = await _scope_labels(db, users)
        raise HTTPException(status.HTTP_409_CONFLICT, detail={
            "message": f"“{profile.name}” is still used by {len(users)} polling "
                       f"setting{'s' if len(users) != 1 else ''}. Change those first.",
            "used_by": names[:50],
        })
    await db.delete(profile)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Policies ────────────────────────────────────────────────────────────────

async def _check_scope(db: AsyncSession, user: User, scope_type: str, scope_id: int | None) -> None:
    """Admin for anything wider than a device; device changes need write access to it."""
    if scope_type == "device":
        if user.role not in OPERATIONS_ROLES:
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Not allowed")
        if await db.get(Device, scope_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
        await ensure_can_change(db, user, scope_id)
        return
    if user.role != "admin" or user.restricted:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            detail="Only an administrator can change estate, group or branch polling")
    model = {"group": SubnetGroup, "branch": SubnetBranch}.get(scope_type)
    if model is not None and await db.get(model, scope_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"{scope_type.title()} not found")


async def _check_profile(db: AsyncSession, profile_id: int | None) -> None:
    if profile_id is not None and await db.get(PollingProfile, profile_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profile not found")


def _key_filter(stmt, scope_type, scope_id, component, target):
    stmt = stmt.where(PollingPolicy.scope_type == scope_type, PollingPolicy.component == component)
    stmt = stmt.where(PollingPolicy.scope_id.is_(None) if scope_id is None else PollingPolicy.scope_id == scope_id)
    return stmt.where(PollingPolicy.target.is_(None) if target is None else PollingPolicy.target == target)


async def _upsert(db: AsyncSession, user: User, body: PolicyIn) -> tuple[PollingPolicy, bool]:
    existing = (await db.execute(_key_filter(
        select(PollingPolicy), body.scope_type, body.scope_id, body.component, body.target,
    ))).scalar_one_or_none()
    created = existing is None
    policy = existing or PollingPolicy(
        scope_type=body.scope_type, scope_id=body.scope_id, component=body.component,
        target=body.target, created_by=user.id,
    )
    policy.interval_seconds = body.interval_seconds
    policy.profile_id = body.profile_id
    policy.enabled = body.enabled
    if created:
        db.add(policy)
    return policy, created


@router.get("/policies", response_model=list[PolicyOut])
async def list_policies(
    scope_type: str | None = Query(None),
    scope_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    stmt = select(PollingPolicy).order_by(PollingPolicy.scope_type, PollingPolicy.scope_id,
                                          PollingPolicy.component, PollingPolicy.target)
    if scope_type:
        stmt = stmt.where(PollingPolicy.scope_type == scope_type)
    if scope_id is not None:
        stmt = stmt.where(PollingPolicy.scope_id == scope_id)
    rows = (await db.execute(stmt)).scalars().all()
    scope = await allowed_device_ids(db, user)
    if scope is not None:
        rows = [r for r in rows if r.scope_type != "device" or r.scope_id in scope]
    return rows


@router.post("/policies", response_model=PolicyOut)
async def save_policy(body: PolicyIn, response: Response, db: AsyncSession = Depends(get_db),
                      user: User = Depends(require_role(OPERATIONS_ROLES))):
    """Create, or replace the policy already set on the same scope, component and target."""
    await _check_scope(db, user, body.scope_type, body.scope_id)
    await _check_profile(db, body.profile_id)
    policy, created = await _upsert(db, user, body)
    await db.commit()
    await db.refresh(policy)
    await _notify_poller()
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return policy


@router.put("/policies/{policy_id}", response_model=PolicyOut)
async def update_policy(policy_id: int, body: PolicyIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(OPERATIONS_ROLES))):
    policy = await db.get(PollingPolicy, policy_id)
    if policy is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Polling setting not found")
    if (body.scope_type, body.scope_id, body.component, body.target) != (
            policy.scope_type, policy.scope_id, policy.component, policy.target):
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            detail="Scope, component and target cannot change; delete and recreate")
    await _check_scope(db, user, policy.scope_type, policy.scope_id)
    await _check_profile(db, body.profile_id)
    policy.interval_seconds = body.interval_seconds
    policy.profile_id = body.profile_id
    policy.enabled = body.enabled
    await db.commit()
    await db.refresh(policy)
    await _notify_poller()
    return policy


@router.delete("/policies/{policy_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_policy(policy_id: int, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(OPERATIONS_ROLES))):
    """Back to inherited."""
    policy = await db.get(PollingPolicy, policy_id)
    if policy is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Polling setting not found")
    await _check_scope(db, user, policy.scope_type, policy.scope_id)
    await db.delete(policy)
    await db.commit()
    await _notify_poller()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/policies/bulk")
async def bulk_policies(body: BulkPolicyIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(OPERATIONS_ROLES))):
    """One interval or profile for many devices, or many interfaces of one."""
    for device_id in set(body.device_ids):
        await _check_scope(db, user, "device", device_id)
    await _check_profile(db, body.profile_id)
    targets = body.targets or [None]
    changed = 0
    for device_id in dict.fromkeys(body.device_ids):
        for target in targets:
            if body.reset:
                result = await db.execute(_key_filter(
                    delete(PollingPolicy), "device", device_id, body.component, target))
                changed += result.rowcount or 0
                continue
            await _upsert(db, user, PolicyIn(
                scope_type="device", scope_id=device_id, component=body.component,
                target=target, interval_seconds=body.interval_seconds,
                profile_id=body.profile_id, enabled=body.enabled,
            ))
            changed += 1
    await db.commit()
    await _notify_poller()
    return {"changed": changed}


# ── Effective schedule ─────────────────────────────────────────────────────

async def _labels(db: AsyncSession) -> dict[tuple[str, int], str]:
    groups = dict((await db.execute(select(SubnetGroup.id, SubnetGroup.name))).all())
    branches = dict((await db.execute(select(SubnetBranch.id, SubnetBranch.name))).all())
    out = {("group", k): f"Group: {v}" for k, v in groups.items()}
    out.update({("branch", k): f"Branch: {v}" for k, v in branches.items()})
    return out


def _source(res: Resolution, labels: dict) -> SourceOut:
    names = {
        "default": "Built-in default", "global": "Global", "critical": "Critical devices",
    }
    if res.scope_type == "device":
        label = "This device"
    elif res.scope_type in names:
        label = names[res.scope_type]
    else:
        label = labels.get((res.scope_type, res.scope_id), res.scope_type.title())
    return SourceOut(scope_type=res.scope_type, scope_id=res.scope_id, label=label,
                     policy_id=res.policy_id)


def _effective(index: PolicyIndex, scope: DeviceScope, component: str, target: str | None,
               now: datetime, labels: dict, own: PolicyRow | None) -> EffectiveOut:
    res = resolve(index, scope, component, target, now)
    source = _source(res, labels)
    if own is not None and res.policy_id == own.id and target is not None:
        source.label = f"This {TARGET_LABEL.get(component, 'target')}"
    profile = index.profiles.get(res.profile_id) if res.profile_id else None
    return EffectiveOut(
        component=component, target=target, interval=res.interval, polled=res.polled,
        source=source, profile_id=res.profile_id,
        profile_name=profile.name if profile else None, window=res.window,
        next_change=res.valid_until, own_policy_id=own.id if own else None,
    )


async def _known_targets(db: AsyncSession, device_id: int) -> dict[str, list[str]]:
    """Interface and mount names the device has reported in the last day."""
    out = {}
    for component, metric, key in (("interfaces", "if_oper_status", "interface"),
                                    ("storage", "storage_used_pct", "mount")):
        names = (await db.execute(
            select(Metric.labels[key].astext).distinct()
            .where(Metric.device_id == device_id, Metric.metric_name == metric,
                   Metric.timestamp > datetime.now(timezone.utc) - timedelta(days=1))
        )).scalars().all()
        out[component] = sorted(n for n in names if n)
    return out


@router.get("/effective")
async def effective(
    device_id: int | None = Query(None),
    scope_type: str | None = Query(None, pattern="^(global|group|branch|critical)$"),
    scope_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    """What each component polls at now, and where that setting comes from.

    For a device, also every interface and mount it has reported, with any
    setting of its own. For a group, branch, the critical devices or the
    estate: what a device there with no overrides of its own would get.
    """
    now = datetime.now(timezone.utc)
    index = await load_index(db)
    labels = await _labels(db)

    if device_id is not None:
        await ensure_device_access(db, user, device_id)
        device = await db.get(Device, device_id)
        if device is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
        scope = await device_scope(db, device)
        own = {(k[2], k[3]): row for k, row in index.by_key.items()
               if k[0] == "device" and k[1] == device_id}
        components = [_effective(index, scope, c, None, now, labels, own.get((c, None)))
                      for c in COMPONENTS]
        targets = {}
        known = await _known_targets(db, device_id)
        for component in TARGETED_COMPONENTS:
            names = set(known.get(component, [])) | set(index.device_targets(device_id, component))
            targets[component] = [
                _effective(index, scope, component, name, now, labels, own.get((component, name)))
                for name in sorted(names)
            ]
        return {
            "device_id": device_id, "group_id": scope.group_id,
            "branch_chain": list(scope.branch_chain), "is_critical": scope.is_critical,
            "device_all_policy_id": own.get(("all", None)).id if own.get(("all", None)) else None,
            "components": components, "targets": targets,
        }

    if scope_type is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Give device_id or scope_type")
    if scope_type in ("group", "branch") and scope_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="scope_id is required")
    if scope_type == "group":
        scope = DeviceScope(device_id=-1, group_id=scope_id)
    elif scope_type == "branch":
        branch = await db.get(SubnetBranch, scope_id)
        if branch is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Branch not found")
        scope = DeviceScope(device_id=-1, group_id=branch.group_id,
                            branch_chain=await branch_chain(db, scope_id))
    elif scope_type == "critical":
        scope = DeviceScope(device_id=-1, is_critical=True)
    else:
        scope = DeviceScope(device_id=-1)
    own = {(k[2]): row for k, row in index.by_key.items()
           if k[0] == scope_type and k[1] == (scope_id if scope_type in ("group", "branch") else None)}
    return {
        "scope_type": scope_type, "scope_id": scope_id,
        "all_policy_id": own.get("all").id if own.get("all") else None,
        "components": [_effective(index, scope, c, None, now, labels, own.get(c))
                       for c in COMPONENTS],
    }


# ── Live job status and "poll now" ──────────────────────────────────────────

@router.get("/status")
async def job_status(device_id: int = Query(...), db: AsyncSession = Depends(get_db),
                     user: User = Depends(require_role(OPERATIONS_ROLES))):
    """What the poller is doing for this device: last and next run of every job."""
    await ensure_device_access(db, user, device_id)
    try:
        client = aioredis.from_url(settings.REDIS_URL)
        try:
            raw = await client.hgetall(STATUS_KEY.format(device_id))
            scheduler = await client.get(SCHEDULER_KEY)
        finally:
            await client.aclose()
    except Exception:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="Poller status is unavailable")
    jobs = []
    for value in raw.values():
        try:
            jobs.append(json.loads(value))
        except Exception:
            continue
    order = {c: i for i, c in enumerate(COMPONENTS)}
    jobs.sort(key=lambda j: (order.get(j.get("component"), 99), j.get("targets") is not None,
                             j.get("targets") or []))
    return {
        "device_id": device_id,
        "scheduler": json.loads(scheduler) if scheduler else None,
        "jobs": jobs,
    }


@router.post("/devices/{device_id}/poll-now", status_code=status.HTTP_202_ACCEPTED)
async def poll_now(device_id: int, db: AsyncSession = Depends(get_db),
                   user: User = Depends(require_role(OPERATIONS_ROLES))):
    """Run every job of this device now, outside its schedule."""
    device = await db.get(Device, device_id)
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
    await ensure_can_change(db, user, device_id)
    await audit.record(
        db, "polling.poll_now",
        object_type="device", object_id=str(device.id), object_label=device.label,
        detail={"ip_address": device.ip_address},
    )
    await db.commit()
    await _notify_poller({"type": "poll_now", "device_id": device_id})
    return {"queued": True}


# ── Helpers ─────────────────────────────────────────────────────────────────

async def _scope_labels(db: AsyncSession, policies) -> list[str]:
    labels = await _labels(db)
    devices = {}
    ids = [p.scope_id for p in policies if p.scope_type == "device"]
    if ids:
        devices = {d.id: d.label for d in (await db.execute(
            select(Device).where(Device.id.in_(ids)))).scalars().all()}
    out = []
    for p in policies:
        if p.scope_type == "device":
            name = devices.get(p.scope_id, f"Device #{p.scope_id}")
            name += f" · {p.target}" if p.target else ""
        elif p.scope_type in ("global", "critical"):
            name = "Global" if p.scope_type == "global" else "Critical devices"
        else:
            name = labels.get((p.scope_type, p.scope_id), p.scope_type)
        out.append(f"{name} ({p.component})")
    return out

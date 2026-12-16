"""Loading policies and a device's scope for the API side.

The poller builds the same objects for the whole estate at once
(scheduler.load_snapshot); these are the per-request versions.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.collection.policy import DeviceScope, PolicyIndex, PolicyRow, resolve
from app.collection.scheduler import profile_def


async def load_index(db: AsyncSession) -> PolicyIndex:
    from app.models.polling import PollingPolicy, PollingProfile
    policies = (await db.execute(select(PollingPolicy))).scalars().all()
    profiles = (await db.execute(select(PollingProfile))).scalars().all()
    return PolicyIndex.build(
        [PolicyRow(id=p.id, scope_type=p.scope_type, scope_id=p.scope_id, component=p.component,
                   target=p.target, interval=p.interval_seconds, profile_id=p.profile_id,
                   enabled=p.enabled) for p in policies],
        [profile_def(p) for p in profiles],
    )


async def branch_chain(db: AsyncSession, branch_id: int | None) -> tuple[int, ...]:
    from app.models.subnet_group import SubnetBranch
    parents = dict((await db.execute(select(SubnetBranch.id, SubnetBranch.parent_id))).all())
    chain: list[int] = []
    while branch_id is not None and branch_id not in chain:
        chain.append(branch_id)
        branch_id = parents.get(branch_id)
    return tuple(chain)


async def device_scope(db: AsyncSession, device) -> DeviceScope:
    from app.core.access import load_membership
    from app.models.subnet_group import SubnetBranchDevice
    membership = await load_membership(db)
    gid = next((g for g, members in membership.items() if device.id in members), None)
    branch = None
    if gid is not None:
        branch = (await db.execute(select(SubnetBranchDevice.branch_id).where(
            SubnetBranchDevice.group_id == gid, SubnetBranchDevice.device_id == device.id,
        ))).scalar_one_or_none()
    return DeviceScope(device_id=device.id, group_id=gid,
                       branch_chain=await branch_chain(db, branch),
                       is_critical=bool(device.is_critical))


async def slowest_interval(db: AsyncSession, device_id: int, component: str) -> int | None:
    """The longest interval any part of `component` on this device polls at now.

    What decides how far apart two consecutive samples can legitimately be,
    and so where a gap in the data starts. None if the device is unknown.
    """
    from app.models.device import Device
    device = await db.get(Device, device_id)
    if device is None:
        return None
    index = await load_index(db)
    scope = await device_scope(db, device)
    now = datetime.now(timezone.utc)
    intervals = [resolve(index, scope, component, None, now).interval]
    for target in index.device_targets(device_id, component):
        intervals.append(resolve(index, scope, component, target, now).interval)
    polled = [i for i in intervals if i is not None]
    return max(polled) if polled else None


async def estate_slowest_interval(db: AsyncSession, components: tuple[str, ...]) -> int:
    """An upper bound on how long any device may go between samples of these
    components, from the policies and profiles in force. Cheap: reads the
    policy tables, not the devices."""
    from app.collection.limits import limits_for
    from app.collection.policy import ALL
    index = await load_index(db)
    slowest = max(limits_for(c).default for c in components)
    for row in index.by_key.values():
        if row.component not in components and row.component != ALL or not row.enabled:
            continue
        if row.interval is not None:
            values = [row.interval]
        else:
            profile = index.profiles.get(row.profile_id)
            if profile is None:
                continue
            values = [w.interval for w in profile.windows] + [profile.default_interval]
        for c in components:
            if row.component in (c, ALL):
                lim = limits_for(c)
                slowest = max([slowest] + [lim.clamp(v) for v in values if v is not None])
    return slowest

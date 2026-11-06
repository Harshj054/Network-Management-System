"""Which devices an account may see and change.

Every route that returns or acts on device data goes through this module, so
the rule lives in one place:

    admin                 every device
    device_scope 'all'    every device
    device_scope 'groups' devices in the groups it holds a current grant for

A grant can be limited to a branch, can expire, and is either view or operate.
Its level can only narrow what the account's role allows. An auditor's grants
are always view, yet it may scan and delete devices and edit the topology on any
device it can see: see actionable_device_ids. Every other change stays closed to
it, because those routes refuse the role outright.

A restricted account with no current grant sees nothing. Failing closed is
deliberate: losing the last grant must not hand anyone the whole estate.

Answers are computed per request, so a change takes effect on the account's next
request rather than at its next login.
"""
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.membership import Rules, build_rules, compute_membership
from app.models.device import Device
from app.models.subnet_group import (
    SubnetBranch,
    SubnetBranchDevice,
    SubnetGroupEntry,
    SubnetGroupUser,
)
from app.models.user import User

LEVEL_VIEW, LEVEL_OPERATE = "view", "operate"


def descendants(branches, root_id: int) -> set[int]:
    """The branch and everything beneath it."""
    children: dict[int | None, list[int]] = {}
    for b in branches:
        children.setdefault(b.parent_id, []).append(b.id)
    found, stack = set(), [root_id]
    while stack:
        current = stack.pop()
        if current not in found:
            found.add(current)
            stack.extend(children.get(current, []))
    return found


async def load_rules(db: AsyncSession) -> dict[int, Rules]:
    rows = (await db.execute(select(SubnetGroupEntry))).scalars().all()
    by_group: dict[int, list] = {}
    for entry in rows:
        by_group.setdefault(entry.group_id, []).append(entry)
    return {gid: build_rules(entries) for gid, entries in by_group.items()}


async def load_membership(db: AsyncSession) -> dict[int, set[int]]:
    devices = (await db.execute(select(Device.id, Device.ip_address))).all()
    return compute_membership(await load_rules(db), [tuple(d) for d in devices])


async def branch_device_ids(db: AsyncSession, group_id: int, branch_id: int) -> set[int]:
    """Devices assigned to a branch or to any branch beneath it."""
    branches = (await db.execute(
        select(SubnetBranch).where(SubnetBranch.group_id == group_id)
    )).scalars().all()
    wanted = descendants(branches, branch_id)
    rows = await db.execute(
        select(SubnetBranchDevice.device_id).where(
            SubnetBranchDevice.group_id == group_id,
            SubnetBranchDevice.branch_id.in_(wanted),
        )
    )
    return set(rows.scalars().all())


async def current_grants(db: AsyncSession, user: User) -> list[SubnetGroupUser]:
    rows = await db.execute(
        select(SubnetGroupUser).where(
            SubnetGroupUser.user_id == user.id,
            or_(
                SubnetGroupUser.expires_at.is_(None),
                SubnetGroupUser.expires_at > datetime.now(timezone.utc),
            ),
        )
    )
    return list(rows.scalars().all())


async def allowed_device_ids(
    db: AsyncSession, user: User, write: bool = False,
) -> set[int] | None:
    """The device ids this account may see, or change when `write` is set.

    None means every device.
    """
    if not user.restricted:
        return None

    grants = await current_grants(db, user)
    if write:
        grants = [g for g in grants if g.access_level == LEVEL_OPERATE]
    if not grants:
        return set()

    members = await load_membership(db)
    allowed: set[int] = set()
    for grant in grants:
        ids = members.get(grant.group_id, set())
        if grant.branch_id is not None:
            ids = ids & await branch_device_ids(db, grant.group_id, grant.branch_id)
        allowed |= ids
    return allowed


async def actionable_device_ids(db: AsyncSession, user: User) -> set[int] | None:
    """Devices this account may scan, delete or edit on the topology.

    For an auditor that is whatever it can see, whatever level its grants hold.
    Not for SSH, which reads the grant level directly.
    """
    return await allowed_device_ids(db, user, write=user.role != "auditor")


async def group_scope_ids(
    db: AsyncSession, user: User, group_id: int, branch_id: int | None = None,
) -> set[int]:
    """Devices in a group or branch that this account may see, for filters."""
    members = await load_membership(db)
    if group_id not in members:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Group not found")
    ids = members[group_id]
    if branch_id is not None:
        ids = ids & await branch_device_ids(db, group_id, branch_id)
    scope = await allowed_device_ids(db, user)
    return ids if scope is None else ids & scope


async def ensure_device_access(db: AsyncSession, user: User, device_id: int) -> None:
    """404, not 403: a restricted account learns nothing about what exists."""
    scope = await allowed_device_ids(db, user)
    if scope is not None and device_id not in scope:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")


async def ensure_can_change(db: AsyncSession, user: User, *device_ids: int) -> None:
    """404 for a device it cannot see, 403 for one it can only view."""
    scope = await allowed_device_ids(db, user)
    if scope is None:
        return
    if not set(device_ids) <= scope:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Device not found")
    writable = await actionable_device_ids(db, user)
    if not set(device_ids) <= writable:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="You have view-only access to this device",
        )


def refuse_if_restricted(user: User, message: str) -> None:
    """For actions that reach across the whole estate, like a discovery scan."""
    if user.restricted:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=message)

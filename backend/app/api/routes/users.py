"""Account administration.

There is no delete. The `users` table is shared with another product whose
tables reference it, so deleting a row reaches beyond this application. Disabling
an account is what ends its access here.
"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_role
from app.core.access import branch_device_ids, load_membership
from app.core.database import get_db
from app.core.security import hash_password
from app.models.audit_event import AuditEvent
from app.models.subnet_group import SubnetBranch, SubnetGroup, SubnetGroupUser
from app.models.user import User
from app.schemas.subnet_group import AdminUserCreate, AdminUserOut, AdminUserUpdate, ResetPassword
from app.schemas.user import AccountGrant, AccountListItem, BulkActiveRequest

router = APIRouter(prefix="/users", tags=["users"])

admin_only = require_role(["admin"])


async def _groups_by_user(db: AsyncSession) -> dict[int, list[str]]:
    rows = await db.execute(
        select(SubnetGroupUser.user_id, SubnetGroup.name)
        .join(SubnetGroup, SubnetGroup.id == SubnetGroupUser.group_id)
        .order_by(SubnetGroup.name)
    )
    groups: dict[int, list[str]] = {}
    for user_id, name in rows.all():
        groups.setdefault(user_id, []).append(name)
    return groups


def _out(user: User, groups: list[str]) -> AdminUserOut:
    return AdminUserOut(
        id=user.id, username=user.username, role=user.role,
        is_active=bool(user.is_active), must_change_password=user.must_change_password,
        device_scope=user.device_scope, groups=groups,
    )


async def _get_user(db: AsyncSession, user_id: int) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Account not found")
    return user


@router.get("/accounts", response_model=list[AccountListItem])
async def list_accounts(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Full account view: grants, branches, scope sizes and last login.

    `/users` stays small for the per-group grant form; this is the richer
    payload for the standalone Accounts page. Everything is read in a handful
    of set-based queries, never one query per account.
    """
    users = (await db.execute(select(User).order_by(func.lower(User.username)))).scalars().all()
    rows = (await db.execute(
        select(SubnetGroupUser, SubnetGroup.name, SubnetBranch.name)
        .join(SubnetGroup, SubnetGroup.id == SubnetGroupUser.group_id)
        .outerjoin(SubnetBranch, SubnetBranch.id == SubnetGroupUser.branch_id)
        .order_by(func.lower(SubnetGroup.name))
    )).all()

    membership = await load_membership(db)
    branch_cache: dict[tuple[int, int], set[int]] = {}
    now = datetime.now(timezone.utc)
    by_user: dict[int, list[AccountGrant]] = {}
    for grant, group_name, branch_name in rows:
        ids = set(membership.get(grant.group_id, set()))
        if grant.branch_id is not None:
            key = (grant.group_id, grant.branch_id)
            if key not in branch_cache:
                branch_cache[key] = await branch_device_ids(db, *key)
            ids &= branch_cache[key]
        by_user.setdefault(grant.user_id, []).append(AccountGrant(
            group_id=grant.group_id, group_name=group_name,
            access_level=grant.access_level,
            branch_id=grant.branch_id, branch_name=branch_name,
            expires_at=grant.expires_at,
            expired=bool(grant.expires_at and grant.expires_at <= now),
            granted_at=grant.granted_at, device_count=len(ids),
        ))

    logins: dict[str, datetime] = {}
    if users:
        names = [u.username for u in users]
        for name, at in (await db.execute(
            select(AuditEvent.actor_name, func.max(AuditEvent.occurred_at))
            .where(AuditEvent.action == "auth.login", AuditEvent.actor_name.in_(names))
            .group_by(AuditEvent.actor_name)
        )).all():
            logins[name] = at

    return [AccountListItem(
        id=u.id, username=u.username, role=u.role,
        is_active=bool(u.is_active), must_change_password=u.must_change_password,
        device_scope=u.device_scope,
        groups=[g.group_name for g in by_user.get(u.id, [])],
        grants=by_user.get(u.id, []),
        last_login=logins.get(u.username),
    ) for u in users]


@router.post("/bulk-active")
async def set_active(
    body: BulkActiveRequest,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(admin_only),
):
    """Enable or disable several accounts, keeping at least one admin active."""
    ids = sorted(set(body.user_ids))
    if not body.is_active and admin.id in ids:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="You cannot disable your own account")
    users = (await db.execute(select(User).where(User.id.in_(ids)))).scalars().all()
    if len(users) != len(ids):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Some accounts no longer exist")
    for user in users:
        user.is_active = body.is_active
    await db.commit()
    return {"updated": len(users)}


@router.get("", response_model=list[AdminUserOut])
async def list_users(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    users = (await db.execute(select(User).order_by(func.lower(User.username)))).scalars().all()
    groups = await _groups_by_user(db)
    return [_out(u, groups.get(u.id, [])) for u in users]


@router.post("", response_model=AdminUserOut, status_code=status.HTTP_201_CREATED)
async def create_user(
    body: AdminUserCreate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(admin_only),
):
    """Create an account with a temporary password it must replace at first login."""
    taken = await db.execute(
        select(User.id).where(func.lower(User.username) == body.username.lower())
    )
    if taken.first() is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="This username is already taken")
    user = User(
        username=body.username, role=body.role, is_active=True,
        hashed_password=hash_password(body.password),
        must_change_password=True, device_scope=body.device_scope,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return _out(user, [])


@router.put("/{user_id}", response_model=AdminUserOut)
async def update_user(
    user_id: int,
    body: AdminUserUpdate,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(admin_only),
):
    user = await _get_user(db, user_id)

    # Keeps at least one person able to reach this page: an administrator cannot
    # take their own access away, so there is always one left to act.
    if user.id == admin.id:
        if body.is_active is False:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="You cannot disable your own account")
        if body.role is not None and body.role != "admin":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="You cannot change your own role")

    if body.role is not None:
        user.role = body.role
    if body.is_active is not None:
        user.is_active = body.is_active
    if body.device_scope is not None:
        user.device_scope = body.device_scope
    await db.commit()
    await db.refresh(user)
    return _out(user, (await _groups_by_user(db)).get(user.id, []))


@router.post("/{user_id}/reset-password", status_code=status.HTTP_204_NO_CONTENT)
async def reset_password(
    user_id: int,
    body: ResetPassword,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(admin_only),
):
    """Set a temporary password, which the account must replace at next login."""
    user = await _get_user(db, user_id)
    if user.id == admin.id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Change your own password from your account instead",
        )
    user.hashed_password = hash_password(body.new_password)
    user.must_change_password = True
    await db.commit()

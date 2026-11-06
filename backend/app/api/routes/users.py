"""Account administration.

There is no delete. The `users` table is shared with another product whose
tables reference it, so deleting a row reaches beyond this application. Disabling
an account is what ends its access here.
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_role
from app.core.database import get_db
from app.core.security import hash_password
from app.models.subnet_group import SubnetGroup, SubnetGroupUser
from app.models.user import User
from app.schemas.subnet_group import AdminUserCreate, AdminUserOut, AdminUserUpdate, ResetPassword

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

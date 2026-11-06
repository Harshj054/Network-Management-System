from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.core.config import settings
from app.core.database import get_db
from app.core.security import (
    create_access_token,
    hash_password,
    password_problem,
    verify_password,
)
from app.models.user import User
from app.schemas.user import ChangePassword, LoginRequest, Token, UserOut
from app.api.deps import get_current_user

router = APIRouter(prefix="/auth", tags=["auth"])


async def _authenticate(
    request: Request, db: AsyncSession, username: str, password: str
) -> dict:
    """Resolve a login attempt and record the outcome.

    Both outcomes are audited, and the failure case matters more: a trail
    that only contains successful logins cannot show a password-guessing run,
    which is the single most common thing an auditor looks for. The username
    offered is recorded, the password never is, and the actor stays
    `anonymous` because nothing about the attempt was proven.

    The reason is recorded separately from the message returned to the
    caller, which stays a flat "Invalid credentials": the trail needs to
    distinguish "no such account" from "wrong password", and an unauthen-
    ticated client must not be able to.
    """
    ip = audit.client_ip(request, settings.trusted_proxies_set)
    agent = request.headers.get("user-agent")
    who = audit.anonymous_actor(source_ip=ip, user_agent=agent, claimed=username)

    result = await db.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()

    if user is None or not verify_password(password, user.hashed_password):
        await audit.record(
            db, "auth.login.failed",
            actor=who,
            object_type="user",
            object_label=username[:255],
            outcome=audit.OUTCOME_FAILURE,
            detail={
                "username": username,
                "reason": "unknown username" if user is None else "bad password",
            },
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
        )

    if not user.is_active:
        await audit.record(
            db, "auth.login.denied",
            actor=who,
            object_type="user",
            object_id=user.id,
            object_label=user.username,
            outcome=audit.OUTCOME_DENIED,
            detail={"username": username, "reason": "account disabled"},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Account disabled"
        )

    await audit.record(
        db, "auth.login",
        actor=audit.AuditActor(
            type=audit.ACTOR_USER, id=user.id, name=user.username,
            source_ip=ip, user_agent=agent,
        ),
        object_type="user",
        object_id=user.id,
        object_label=user.username,
        detail={"role": user.role},
    )
    await db.commit()

    token = create_access_token({"sub": user.username, "role": user.role})
    return {"access_token": token, "token_type": "bearer"}


@router.post("/login", response_model=Token)
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
):
    return await _authenticate(request, db, form_data.username, form_data.password)


@router.post("/login/json", response_model=Token)
async def login_json(
    request: Request,
    body: LoginRequest,
    db: AsyncSession = Depends(get_db),
):
    return await _authenticate(request, db, body.username, body.password)


@router.get("/me", response_model=UserOut)
async def read_current_user(current_user: User = Depends(get_current_user)):
    return current_user


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    body: ChangePassword,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Replace your own password. Also clears the first-login requirement.

    The new password is held to a stricter rule than an administrator's default,
    and cannot be the password it replaces, so a forced change has to be a real
    change. The audit listener records the update with the hash redacted.
    """
    if not verify_password(body.current_password, current_user.hashed_password):
        await audit.record_standalone(
            "auth.password.change.failed",
            object_type="user", object_id=current_user.id,
            object_label=current_user.username,
            outcome=audit.OUTCOME_FAILURE,
            detail={"reason": "current password did not match"},
        )
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")

    problem = password_problem(body.new_password, current_user.username)
    if problem:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=problem)
    if verify_password(body.new_password, current_user.hashed_password):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Choose a password different from your current one",
        )

    current_user.hashed_password = hash_password(body.new_password)
    current_user.must_change_password = False
    await db.commit()

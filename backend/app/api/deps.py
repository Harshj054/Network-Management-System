from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.core.config import settings
from app.core.database import get_db
from app.core.security import decode_access_token
from app.models.user import User

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

# Full audit read. Everyone else sees a restricted view -- see
# app/api/routes/audit.py.
AUDIT_READ_ROLES = ["admin", "auditor"]

# The day-to-day monitoring data behind the Dashboard, MIB Browser, Alerts and
# Logs pages. An auditor works from Inventory, Topology and Audit instead.
OPERATIONS_ROLES = ["admin", "operator"]

# Scanning devices and editing the topology.
ACTION_ROLES = ["admin", "operator", "auditor"]

# All an account can reach while it still holds a password someone else chose.
PASSWORD_CHANGE_PATHS = {"/api/auth/me", "/api/auth/change-password"}


def bind_actor(request: Request, user: User) -> None:
    """Make the authenticated identity available to the audit recorder.

    Set here, in the one dependency every authenticated route already
    depends on, rather than threaded through forty handler signatures that
    currently bind the user to `_` and discard it. Starlette gives each
    request its own context, so this cannot bleed between requests.
    """
    audit.set_actor(
        audit.AuditActor(
            type=audit.ACTOR_USER,
            id=user.id,
            name=user.username,
            source_ip=audit.client_ip(request, settings.trusted_proxies_set),
            user_agent=request.headers.get("user-agent"),
        )
    )


async def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    payload = decode_access_token(token)
    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    username: str | None = payload.get("sub")
    if username is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    result = await db.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive")
    bind_actor(request, user)
    if user.must_change_password and request.url.path not in PASSWORD_CHANGE_PATHS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Change your password to continue",
        )
    return user


def require_role(allowed_roles: list[str]):
    async def role_checker(
        request: Request,
        current_user: User = Depends(get_current_user),
    ) -> User:
        if current_user.role not in allowed_roles:
            # A refused privileged action is audit material in its own right:
            # one 403 is a misconfigured client, forty are someone probing.
            # Recorded on its own session because this one is about to unwind
            # into a 403 and would never commit.
            await audit.record_standalone(
                "auth.access.denied",
                outcome=audit.OUTCOME_DENIED,
                detail={
                    "method": request.method,
                    "path": request.url.path,
                    "role": current_user.role,
                    "required": sorted(allowed_roles),
                },
            )
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")
        return current_user
    return role_checker

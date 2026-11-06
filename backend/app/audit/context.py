"""Who is acting, carried out of band.

Every mutating handler in this codebase already resolves the authenticated
user and then discards it -- `_: User = Depends(require_role([...]))`. Rather
than change forty signatures to thread an actor down to the ORM layer, the
resolved identity is parked in a ContextVar that the flush listener reads.

Starlette handles each request in its own task, and a task gets its own copy
of the context, so one request cannot observe or clobber another's actor.
Anything running outside a request -- the poller, the config worker, the
syslog receiver, a migration -- finds the var unset and is attributed to the
component named by NMS_COMPONENT. There is no fallback to a human.
"""
import os
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


def _detect_component() -> str:
    """Name this process for the trail.

    NMS_COMPONENT wins, but it is not relied on. The workers run under
    long-lived screen supervisors whose environment was fixed when the
    supervisor started, so editing a run script does not reach an already
    running loop -- and an unset variable would silently attribute every
    poller-driven inventory change to "system:api". Falling back to the
    entry point's own filename means the attribution is right even when the
    environment is not.
    """
    explicit = os.environ.get("NMS_COMPONENT")
    if explicit:
        return explicit

    entry = os.path.basename(sys.argv[0] or "")
    known = {
        "poller_worker.py": "poller",
        "discovery_worker.py": "discovery",
        "syslog_receiver.py": "syslog",
        "topology_discovery.py": "topology",
        "manage.py": "manage",
        "audit_verify.py": "audit_verify",
    }
    if entry in known:
        return known[entry]
    if entry in ("uvicorn", "gunicorn", "hypercorn"):
        return "api"
    if entry.endswith(".py"):
        return entry[:-3]
    return "api"


COMPONENT = _detect_component()

ACTOR_USER = "user"
ACTOR_SYSTEM = "system"
ACTOR_ANONYMOUS = "anonymous"


@dataclass(frozen=True)
class AuditActor:
    type: str
    id: int | None
    name: str
    source_ip: str | None = None
    user_agent: str | None = None


_actor: ContextVar[AuditActor | None] = ContextVar("nms_audit_actor", default=None)


def system_actor(component: str | None = None) -> AuditActor:
    name = f"system:{component or COMPONENT}"
    return AuditActor(type=ACTOR_SYSTEM, id=None, name=name)


def anonymous_actor(source_ip: str | None = None, user_agent: str | None = None,
                    claimed: str | None = None) -> AuditActor:
    """An unauthenticated caller.

    `claimed` is the username offered at a failed login. It is recorded as
    part of the name because "someone tried to log in as admin" is the whole
    value of the event, but the actor type stays anonymous: the claim was
    never proven and must not read like an authenticated identity.
    """
    name = f"anonymous:{claimed}" if claimed else "anonymous"
    return AuditActor(
        type=ACTOR_ANONYMOUS, id=None, name=name[:100],
        source_ip=source_ip, user_agent=user_agent,
    )


def current_actor() -> AuditActor:
    return _actor.get() or system_actor()


def set_actor(actor: AuditActor):
    """Bind the actor for the remainder of this context. Returns the token."""
    return _actor.set(actor)


def reset_actor(token) -> None:
    _actor.reset(token)


@contextmanager
def use_actor(actor: AuditActor):
    token = _actor.set(actor)
    try:
        yield actor
    finally:
        _actor.reset(token)


def client_ip(request, trusted_proxies: set[str] | None = None) -> str | None:
    """The caller's address, preferring the peer over anything it can forge.

    X-Forwarded-For is honoured only when the immediate peer is a configured
    trusted proxy. Otherwise any client could put whatever it liked in the
    header and the trail would record an address of the attacker's choosing,
    which is worse than recording none: a wrong value in an audit log is
    evidence pointing at an innocent host.
    """
    peer = getattr(getattr(request, "client", None), "host", None)
    if not trusted_proxies or peer not in trusted_proxies:
        return peer
    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded:
        return peer
    return forwarded.split(",")[0].strip()[:45] or peer

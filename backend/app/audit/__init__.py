"""Audit trail: append-only, hash-chained, actor-attributed.

Public surface:

    from app import audit
    await audit.record(db, "auth.login.failed", ...)   # explicit events
    audit.install()                                     # ORM capture listeners

Automatic capture of ORM changes needs no call site: `install()` registers
flush listeners for every class in `registry.AUDITED`.
"""
from app.audit import anchor, context, verify
from app.audit.context import (
    ACTOR_ANONYMOUS,
    ACTOR_SYSTEM,
    ACTOR_USER,
    AuditActor,
    anonymous_actor,
    client_ip,
    current_actor,
    reset_actor,
    set_actor,
    system_actor,
    use_actor,
)
from app.audit.recorder import (
    OUTCOME_DENIED,
    OUTCOME_FAILURE,
    OUTCOME_SUCCESS,
    install,
    record,
    record_standalone,
)

__all__ = [
    "ACTOR_ANONYMOUS", "ACTOR_SYSTEM", "ACTOR_USER",
    "AuditActor", "anonymous_actor", "client_ip", "current_actor",
    "reset_actor", "set_actor", "system_actor", "use_actor",
    "OUTCOME_DENIED", "OUTCOME_FAILURE", "OUTCOME_SUCCESS",
    "install", "record", "record_standalone",
    "anchor", "context", "verify",
]

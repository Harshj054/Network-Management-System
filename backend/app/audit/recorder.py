"""Writing the trail: chain append, automatic capture, explicit capture.

Three things live here because they must agree on one append path:

* `_append_sync` -- the only code in the application that inserts into
  audit_events. Everything funnels through it so the advisory lock, the
  sequence allocation and the hashing cannot be done two different ways.
* the `before_flush`/`after_flush` listeners -- automatic capture of ORM
  changes to the classes in `registry.AUDITED`.
* `record()` -- explicit capture of things that are not database mutations:
  failed logins, SSH sessions, downloads, denials.

Transaction coupling is deliberate: the audit row is inserted on the same
connection, inside the same transaction, as the change it describes. A
rolled-back change therefore leaves no audit row claiming it happened, and a
committed change cannot lose its row to a separate failed write. The price is
that the trail cannot outlive a rollback -- which is correct, since there is
nothing to attest.
"""
import logging
from datetime import datetime, timezone

from sqlalchemy import event, insert, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.inspection import inspect as sa_inspect
from sqlalchemy.orm import Session

from app.audit.canonical import GENESIS_HASH, row_hash
from app.audit.context import AuditActor, current_actor
from app.audit.redaction import (
    ModelAudit,
    scrub,
    secret_transition,
)
from app.audit.registry import spec_for
from app.models.audit_event import AuditEvent

log = logging.getLogger("nms.audit")

# One fixed key, so every writer in every process contends on the same lock.
# A literal rather than hashtext() of a name: hashtext is not documented as
# stable across major versions, and a silent change of key would silently
# allow two writers to fork the chain.
CHAIN_LOCK_KEY = 4_711_020_983_551_207

_PENDING = "nms_audit_pending"
_GUARD = "nms_audit_emitting"

OUTCOME_SUCCESS = "success"
OUTCOME_FAILURE = "failure"
OUTCOME_DENIED = "denied"


# ──────────────────────────────── the append ────────────────────────────────


def _append_sync(session: Session, events: list[dict]) -> list[int]:
    """Insert hash-chained rows. Requires an open transaction.

    `pg_advisory_xact_lock` is taken before the head is read, because
    prev_hash is a read-modify-write on a single global value: two
    transactions reading the same head would each write a row pointing at it
    and the chain would fork into two branches, both of which verify. The
    lock is released by PostgreSQL when the transaction ends, so there is no
    path where an error leaves it held.

    Serialising every audit write is affordable only because this table never
    sees machine-rate traffic -- see registry.AUDITED, and the absence of
    Metric from it.
    """
    if not events:
        return []

    session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": CHAIN_LOCK_KEY})

    head = session.execute(
        text("SELECT row_hash FROM audit_events ORDER BY seq DESC LIMIT 1")
    ).first()
    prev = head[0] if head else GENESIS_HASH

    rows: list[dict] = []
    seqs: list[int] = []
    for ev in events:
        seq = session.execute(
            text("SELECT nextval(pg_get_serial_sequence('audit_events', 'seq'))")
        ).scalar()
        payload = dict(ev)
        payload["seq"] = seq
        digest = row_hash(prev, payload)
        rows.append({**payload, "prev_hash": prev, "row_hash": digest})
        seqs.append(seq)
        prev = digest

    session.execute(insert(AuditEvent), rows)
    return seqs


def _event_dict(
    action: str,
    *,
    actor: AuditActor | None = None,
    object_type: str | None = None,
    object_id=None,
    object_label: str | None = None,
    outcome: str = OUTCOME_SUCCESS,
    detail: dict | None = None,
    occurred_at: datetime | None = None,
) -> dict:
    who = actor or current_actor()
    return {
        "occurred_at": occurred_at or datetime.now(timezone.utc),
        "actor_type": who.type,
        "actor_id": who.id,
        "actor_name": who.name[:100],
        "source_ip": (who.source_ip or None),
        "user_agent": (who.user_agent[:255] if who.user_agent else None),
        "action": action[:64],
        "object_type": object_type[:32] if object_type else None,
        "object_id": str(object_id)[:64] if object_id is not None else None,
        "object_label": object_label[:255] if object_label else None,
        "outcome": outcome,
        # Last line of defence. The allowlist in registry.AUDITED is the real
        # guarantee for ORM changes, but record() callers pass free-form
        # dicts, and this is where a `password` key in one of them dies.
        "detail": scrub(detail or {}),
    }


async def record(db: AsyncSession, action: str, **kwargs) -> int | None:
    """Record an event that is not an ORM mutation.

    Does not commit: the caller decides, so the event joins the transaction
    of whatever it describes. Never raises -- an audit failure must not turn
    a successful operation into a 500, because the operation already happened
    and reporting it as failed would put a lie in front of the user. The
    failure is logged loudly instead.
    """
    try:
        payload = _event_dict(action, **kwargs)
        # A SAVEPOINT bounds the advisory lock: if the append fails, rolling
        # back the savepoint releases the lock instead of leaving the caller's
        # transaction holding it until something eventually closes the session.
        async with db.begin_nested():
            seqs = await db.run_sync(lambda s: _append_sync(s, [payload]))
        return seqs[0] if seqs else None
    except Exception:
        log.exception("audit: failed to record %s", action)
        return None


async def record_standalone(action: str, **kwargs) -> int | None:
    """Record an event with its own session and commit.

    For code paths that have no request-scoped session to join -- the SSH
    WebSocket, the workers -- where the alternative is no event at all.
    """
    from app.core.database import AsyncSessionLocal

    try:
        async with AsyncSessionLocal() as session:
            seq = await record(session, action, **kwargs)
            await session.commit()
            return seq
    except Exception:
        log.exception("audit: failed to record standalone %s", action)
        return None


# ───────────────────────── automatic ORM capture ──────────────────────────


def _label(obj, spec: ModelAudit) -> str | None:
    parts = []
    for name in spec.label_fields:
        val = getattr(obj, name, None)
        if val:
            parts.append(str(val))
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0][:255]
    return f"{parts[0]} ({parts[1]})"[:255]


def _field_values(obj, spec: ModelAudit) -> dict:
    return {f: scrub(getattr(obj, f, None)) for f in spec.fields}


def _collection_delta(obj, spec: ModelAudit) -> dict:
    """Membership changes on an audited relationship collection."""
    out = {}
    state = sa_inspect(obj)
    for name in spec.collection_fields:
        try:
            hist = state.attrs[name].history
        except KeyError:
            continue
        if not hist.has_changes():
            continue
        def ident(items):
            return [
                {"id": getattr(i, "id", None), "label": getattr(i, "name", None)}
                for i in items
            ]
        delta = {}
        if hist.added:
            delta["attached"] = ident(hist.added)
        if hist.deleted:
            delta["detached"] = ident(hist.deleted)
        if delta:
            out[name] = delta
    return out


def _describe(obj, spec: ModelAudit, op: str, actor: AuditActor) -> dict | None:
    """Build a pending capture, or None when nothing audited actually changed.

    Changes to secret-bearing fields are reported as a list of
    ``{"field": ..., "change": ...}`` rather than as a ``{field: change}``
    mapping. The reason is that redaction.scrub() strips any key whose *name*
    looks like a secret, so a ``{"password": "<changed>"}`` mapping has its
    own marker redacted by the backstop. Putting the field name in a value
    keeps the record legible without exempting any subtree from scrubbing --
    an exemption would be the first thing to go wrong later.
    """
    state = sa_inspect(obj)
    detail: dict = {}

    if op == "create":
        detail["values"] = _field_values(obj, spec)
        sensitive = [
            {"field": f, "change": "<set>"}
            for f in spec.secret_fields
            if getattr(obj, f, None)
        ]
        if sensitive:
            detail["sensitive"] = sensitive

    elif op == "update":
        changed = {}
        for f in spec.fields:
            try:
                hist = state.attrs[f].history
            except KeyError:
                continue
            if not hist.has_changes():
                continue
            before = hist.deleted[0] if hist.deleted else None
            after = hist.added[0] if hist.added else None
            if before == after:
                continue
            changed[f] = {"from": scrub(before), "to": scrub(after)}

        sensitive = []
        for f in spec.secret_fields:
            try:
                hist = state.attrs[f].history
            except KeyError:
                continue
            if not hist.has_changes():
                continue
            before = hist.deleted[0] if hist.deleted else None
            after = hist.added[0] if hist.added else None
            # The two values are compared for equality and nothing else;
            # neither leaves this frame.
            mark = secret_transition(before, after)
            if mark:
                sensitive.append({"field": f, "change": mark})
        links = _collection_delta(obj, spec)

        if not changed and not sensitive and not links:
            # An update that touched only unaudited columns -- Device.updated_at
            # moves on every write via onupdate -- is not an event.
            return None
        if changed:
            detail["changed"] = changed
        if sensitive:
            detail["sensitive"] = sensitive
        if links:
            detail["links"] = links

    elif op == "delete":
        detail["values"] = _field_values(obj, spec)

    return {
        "obj": obj,
        "action": f"{spec.object_type}.{op}",
        "object_type": spec.object_type,
        "object_id": getattr(obj, "id", None),
        "object_label": _label(obj, spec),
        "detail": detail,
        # Stamped now rather than at emit time so the event carries the moment
        # the change was made, not the moment the flush finished.
        "occurred_at": datetime.now(timezone.utc),
        "actor": actor,
    }


def _audit_before_flush(session: Session, flush_context, instances):
    """Collect changes while the ORM still remembers the old values.

    Attribute history is reset by the flush, so capture has to happen here;
    but primary keys of new objects are assigned by the flush, so emission
    has to happen afterwards. Hence two listeners and a pending list.
    """
    if session.info.get(_GUARD):
        return
    pending = session.info.setdefault(_PENDING, [])
    actor = current_actor()
    for op, bucket in (
        ("create", list(session.new)),
        ("update", list(session.dirty)),
        ("delete", list(session.deleted)),
    ):
        for obj in bucket:
            spec = spec_for(obj)
            if spec is None or op not in spec.operations:
                continue
            if actor.type not in spec.actor_types:
                continue
            if op == "update" and not session.is_modified(obj, include_collections=True):
                continue
            try:
                item = _describe(obj, spec, op, actor)
            except Exception:
                log.exception("audit: could not describe %s on %r", op, obj)
                continue
            if item is not None:
                pending.append(item)


def _audit_after_flush(session: Session, flush_context):
    if session.info.get(_GUARD):
        return
    pending = session.info.pop(_PENDING, None)
    if not pending:
        return

    # Re-entrancy guard: _append_sync executes against this same session, and
    # without the flag its INSERT would re-enter these listeners.
    session.info[_GUARD] = True
    try:
        events = []
        for item in pending:
            obj = item["obj"]
            # Resolved now: a newly inserted row had no id before the flush.
            object_id = item["object_id"]
            if object_id is None:
                object_id = getattr(obj, "id", None)
            events.append(
                _event_dict(
                    item["action"],
                    actor=item["actor"],
                    object_type=item["object_type"],
                    object_id=object_id,
                    object_label=item["object_label"],
                    outcome=OUTCOME_SUCCESS,
                    detail=item["detail"],
                    occurred_at=item["occurred_at"],
                )
            )
        _append_sync(session, events)
    except Exception:
        # Re-raised: an ORM change that cannot be audited must not commit
        # silently. The surrounding transaction fails, the change is rolled
        # back, and the caller gets an error -- which is the honest outcome
        # for a system whose point is that changes are recorded.
        log.exception("audit: failed to append %d event(s)", len(pending))
        raise
    finally:
        session.info[_GUARD] = False


def _audit_discard(session: Session, *args):
    """Drop collected-but-unemitted captures when a transaction unwinds.

    Without this, a flush that raises between the two listeners leaves stale
    captures in session.info, and the next successful flush on the same
    session would emit events for changes that were rolled back.
    """
    session.info.pop(_PENDING, None)
    session.info[_GUARD] = False


_INSTALLED = False


def install() -> None:
    """Register the listeners on the Session class. Idempotent."""
    global _INSTALLED
    if _INSTALLED:
        return
    event.listen(Session, "before_flush", _audit_before_flush)
    event.listen(Session, "after_flush", _audit_after_flush)
    event.listen(Session, "after_rollback", _audit_discard)
    event.listen(Session, "after_soft_rollback", _audit_discard)
    _INSTALLED = True

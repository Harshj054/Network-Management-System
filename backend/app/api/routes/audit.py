"""Read access to the activity trail.

There is no write endpoint, and there never will be: rows are produced by
`app.audit.recorder` as a side effect of the change they describe, and
anything a client could POST here would be an unverifiable assertion about
something the server did not observe. There is likewise no update or delete
endpoint -- the database rejects both anyway.
"""
import csv
import io
import json
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import AUDIT_READ_ROLES, get_current_user
from app.core.database import get_db
from app.models.audit_event import AuditEvent
from app.models.user import User
from app.schemas.audit import (
    ActionCount,
    ActorCount,
    AuditEventOut,
    AuditEventPage,
    ChainStatus,
    VerifyResult,
)

router = APIRouter(prefix="/audit", tags=["audit"])

PROVES = (
    "Every row present is unmodified, in its original order, with nothing "
    "removed from or inserted into the middle of the chain."
)
DOES_NOT_PROVE = (
    "That no rows are missing from the end. A truncated tail still verifies. "
    "Use the anchor status for that."
)

MAX_PAGE = 500

# The largest export served in one request. Chosen so the whole thing fits in
# a response without buffering a database cursor open for minutes, and so a
# single click cannot pull an entire multi-year trail.
MAX_EXPORT_ROWS = 100_000

CSV_COLUMNS = (
    "seq", "occurred_at", "actor_type", "actor_id", "actor_name", "source_ip",
    "user_agent", "action", "object_type", "object_id", "object_label",
    "outcome", "detail", "prev_hash", "row_hash",
)


# ── the permission matrix ───────────────────────────────────────────────────
#
#   role       events visible    detail        verify / anchor   bulk export
#   ---------  ----------------  ------------  ----------------  -----------
#   admin      all               full          yes               yes
#   auditor    all               full          yes               yes
#   operator   own only          full          no                own only
#   read-only  own only          withheld      no                no
#
# Three things this encodes deliberately:
#
# * "own only" rather than "none" for operator and read-only. Being able to
#   answer "what did I just do?" is useful and harmless; being able to watch
#   every other account is neither, and would make the trail a surveillance
#   tool for anyone who can log in.
# * `detail` withheld from read-only. The before/after payload is the
#   sensitive part -- it carries old values, inventory detail and the shape
#   of credential changes. The fact and the subject are not sensitive; the
#   content is.
# * Bulk export refused to read-only, not merely stripped. A paginated read
#   of one's own events is a different act from pulling the set down as a
#   file, and the second is the one that shows up in exfiltration.
#
# `auditor` exists so a reviewer does not have to be made an admin to read
# the trail -- which would mean granting write access to everything in order
# to grant read access to the audit.

ROLE_FULL_READ = tuple(AUDIT_READ_ROLES)       # admin, auditor
ROLE_NO_DETAIL = ("read-only",)
ROLE_NO_EXPORT = ("read-only",)

WITHHELD = {"_withheld": "the event detail requires the admin or auditor role"}


def _full_read(user: User) -> bool:
    # The trail covers the whole estate, so an auditor limited to its groups reads
    # only its own events, as an operator does.
    return user.role in ROLE_FULL_READ and not user.restricted


def _may_see_detail(user: User) -> bool:
    return user.role not in ROLE_NO_DETAIL


def _may_export(user: User) -> bool:
    return user.role not in ROLE_NO_EXPORT


def _visible(user: User):
    """The row filter for this user, or None for "everything"."""
    if _full_read(user):
        return None
    return AuditEvent.actor_id == user.id


def _redact_for(user: User, event: AuditEvent) -> AuditEventOut:
    out = AuditEventOut.model_validate(event)
    if not _may_see_detail(user):
        out.detail = dict(WITHHELD)
    return out


def _require_full_read(user: User) -> None:
    if not _full_read(user):
        raise HTTPException(
            status_code=403,
            detail="This action requires the admin or auditor role",
        )


class EventFilters:
    """The filter set, shared by the paged read and the CSV export.

    A dependency class rather than a repeated parameter list, so the two
    endpoints cannot drift apart. An export that quietly honours a different
    filter set from the view it was taken from is worse than no export: the
    file goes into an audit pack as evidence of what the screen showed.
    """

    # Annotated rather than `= Query(...)` defaults, so every default is a
    # plain None. With Query objects as defaults, instantiating this class
    # anywhere other than through FastAPI's dependency resolution -- a test,
    # a report generator, a scheduled export -- silently binds a Query
    # instance as the filter value and the first string operation on it
    # raises. Found exactly that way.
    def __init__(
        self,
        since: datetime | None = None,
        until: datetime | None = None,
        actor_id: int | None = None,
        action: Annotated[
            str | None, Query(description="Exact action, e.g. device.update")
        ] = None,
        action_prefix: Annotated[
            str | None,
            Query(description="Action namespace, e.g. 'credential' or 'auth'"),
        ] = None,
        object_type: str | None = None,
        object_id: str | None = None,
        outcome: Annotated[
            str | None, Query(pattern="^(success|failure|denied)$")
        ] = None,
        q: Annotated[
            str | None,
            Query(description="Substring of actor, action or object label"),
        ] = None,
    ):
        self.since = since
        self.until = until
        self.actor_id = actor_id
        self.action = action
        self.action_prefix = action_prefix
        self.object_type = object_type
        self.object_id = object_id
        self.outcome = outcome
        self.q = q

    def apply(self, stmt):
        if self.since is not None:
            stmt = stmt.where(AuditEvent.occurred_at >= self.since)
        if self.until is not None:
            stmt = stmt.where(AuditEvent.occurred_at <= self.until)
        if self.actor_id is not None:
            stmt = stmt.where(AuditEvent.actor_id == self.actor_id)
        if self.action:
            stmt = stmt.where(AuditEvent.action == self.action)
        if self.action_prefix:
            stmt = stmt.where(AuditEvent.action.startswith(self.action_prefix + "."))
        if self.object_type:
            stmt = stmt.where(AuditEvent.object_type == self.object_type)
        if self.object_id:
            stmt = stmt.where(AuditEvent.object_id == str(self.object_id))
        if self.outcome:
            stmt = stmt.where(AuditEvent.outcome == self.outcome)
        if self.q:
            # Indexed columns only. `detail` is deliberately excluded: the GIN
            # index on it serves containment, not substring, and an unanchored
            # ILIKE over JSONB would sequential-scan the whole trail.
            like = f"%{self.q}%"
            stmt = stmt.where(
                or_(
                    AuditEvent.actor_name.ilike(like),
                    AuditEvent.action.ilike(like),
                    AuditEvent.object_label.ilike(like),
                    AuditEvent.object_id == self.q,
                )
            )
        return stmt

    def describe(self) -> dict:
        """Non-empty filters, for the export's own audit event."""
        out = {}
        for key in ("since", "until", "actor_id", "action", "action_prefix",
                    "object_type", "object_id", "outcome", "q"):
            val = getattr(self, key)
            if val is not None and val != "":
                out[key] = val.isoformat() if isinstance(val, datetime) else val
        return out


@router.get("/events", response_model=AuditEventPage)
async def list_events(
    before_seq: int | None = Query(
        None, description="Return events with seq below this. Omit for the newest page."
    ),
    limit: int = Query(100, ge=1, le=MAX_PAGE),
    filters: EventFilters = Depends(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    stmt = filters.apply(select(AuditEvent))

    scope = _visible(current_user)
    if scope is not None:
        stmt = stmt.where(scope)
    if before_seq is not None:
        stmt = stmt.where(AuditEvent.seq < before_seq)

    # One extra row answers "is there another page" without a COUNT.
    rows = (
        await db.execute(stmt.order_by(AuditEvent.seq.desc()).limit(limit + 1))
    ).scalars().all()

    has_more = len(rows) > limit
    rows = rows[:limit]

    return AuditEventPage(
        events=[_redact_for(current_user, e) for e in rows],
        next_before_seq=rows[-1].seq if rows and has_more else None,
        has_more=has_more,
        restricted_to_self=scope is not None,
    )


@router.get("/actions", response_model=list[ActionCount])
async def list_actions(
    since: datetime | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The action vocabulary actually present, with counts.

    Drives the filter dropdown from the data rather than from a hardcoded
    list, so an action added later cannot become invisible in the UI.
    """
    stmt = select(AuditEvent.action, func.count().label("n")).group_by(AuditEvent.action)
    scope = _visible(current_user)
    if scope is not None:
        stmt = stmt.where(scope)
    if since is not None:
        stmt = stmt.where(AuditEvent.occurred_at >= since)
    rows = (await db.execute(stmt.order_by(func.count().desc()))).all()
    return [ActionCount(action=a, count=n) for a, n in rows]


@router.get("/actors", response_model=list[ActorCount])
async def list_actors(
    since: datetime | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Who appears in the trail, with counts and last activity.

    Grouped by name as well as id because the two do not correspond one to
    one: system components and anonymous login attempts have no actor_id,
    and a deleted user keeps their name on the rows they caused.
    """
    stmt = (
        select(
            AuditEvent.actor_id,
            AuditEvent.actor_name,
            AuditEvent.actor_type,
            func.count().label("n"),
            func.max(AuditEvent.occurred_at).label("last_seen"),
        )
        .group_by(AuditEvent.actor_id, AuditEvent.actor_name, AuditEvent.actor_type)
    )
    scope = _visible(current_user)
    if scope is not None:
        stmt = stmt.where(scope)
    if since is not None:
        stmt = stmt.where(AuditEvent.occurred_at >= since)

    rows = (await db.execute(stmt.order_by(func.count().desc()))).all()
    return [
        ActorCount(actor_id=a, actor_name=n, actor_type=t, count=c, last_seen=seen)
        for a, n, t, c, seen in rows
    ]


@router.get("/objects/{object_type}/{object_id}/history", response_model=list[AuditEventOut])
async def object_history(
    object_type: str,
    object_id: str,
    limit: int = Query(200, ge=1, le=MAX_PAGE),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Everything ever recorded about one device, credential or rule.

    Backs the History button on the device and credential pages. This is the
    question an operator asks first -- "what happened to this box?" -- and
    answering it from the Activity tab would mean filtering a million rows.
    """
    stmt = (
        select(AuditEvent)
        .where(AuditEvent.object_type == object_type)
        .where(AuditEvent.object_id == str(object_id))
    )
    scope = _visible(current_user)
    if scope is not None:
        stmt = stmt.where(scope)
    rows = (
        await db.execute(stmt.order_by(AuditEvent.seq.desc()).limit(limit))
    ).scalars().all()
    return [_redact_for(current_user, e) for e in rows]


@router.get("/events/{seq}", response_model=AuditEventOut)
async def get_event(
    seq: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    event = (
        await db.execute(select(AuditEvent).where(AuditEvent.seq == seq))
    ).scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=404, detail="Audit event not found")
    scope = _visible(current_user)
    if scope is not None and event.actor_id != current_user.id:
        raise HTTPException(status_code=404, detail="Audit event not found")
    return _redact_for(current_user, event)


@router.get("/events.csv")
async def export_events_csv(
    filters: EventFilters = Depends(),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The filtered trail as a CSV file.

    Server-side rather than serialising whatever the browser happens to have
    loaded: the view is paginated, so a client-side export would silently
    produce the first page and label it as the result of the filter. The file
    ends up in an audit pack as evidence of what the filter matched.

    Taking an export is itself recorded, with the filter that produced it and
    the row count. Someone pulling the audit trail down as a file is exactly
    the event an audit should contain.
    """
    if not _may_export(current_user):
        raise HTTPException(
            status_code=403,
            detail="Bulk export requires the operator, auditor or admin role",
        )

    stmt = filters.apply(select(AuditEvent))
    scope = _visible(current_user)
    if scope is not None:
        stmt = stmt.where(scope)

    # Bounded count: the subquery stops at the cap, so this costs the same on
    # a trail of ten million rows as on one of ten thousand. Refusing an
    # oversized export is the point -- a file silently cut off at 100,000
    # rows, with nothing in it to say so, is a misleading document, and
    # misleading documents are what this feature exists to prevent.
    probe = (
        filters.apply(select(AuditEvent.seq))
    )
    if scope is not None:
        probe = probe.where(scope)
    matched = (
        await db.execute(
            select(func.count()).select_from(
                probe.limit(MAX_EXPORT_ROWS + 1).subquery()
            )
        )
    ).scalar_one()

    if matched > MAX_EXPORT_ROWS:
        raise HTTPException(
            status_code=413,
            detail=(
                f"The filter matches more than {MAX_EXPORT_ROWS:,} events. "
                f"Narrow the date range or the filters and export again -- the "
                f"export is refused rather than truncated so the file cannot "
                f"understate what happened."
            ),
        )

    rows = (
        await db.execute(stmt.order_by(AuditEvent.seq.desc()))
    ).scalars().all()

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    include_detail = _may_see_detail(current_user)
    for e in rows:
        detail = e.detail if include_detail else WITHHELD
        writer.writerow([
            e.seq,
            e.occurred_at.isoformat() if e.occurred_at else "",
            e.actor_type,
            e.actor_id if e.actor_id is not None else "",
            e.actor_name,
            e.source_ip or "",
            e.user_agent or "",
            e.action,
            e.object_type or "",
            e.object_id or "",
            e.object_label or "",
            e.outcome,
            json.dumps(detail, separators=(",", ":"), sort_keys=True),
            e.prev_hash,
            e.row_hash,
        ])

    head = await audit.verify.chain_head(db)
    await audit.record(
        db, "audit.export",
        object_type="audit", object_label=f"{len(rows)} events as CSV",
        detail={
            "format": "csv",
            "rows": len(rows),
            "filters": filters.describe() or "none",
            "scope": "own events only" if scope is not None else "all events",
            "detail_included": include_detail,
            # Pins the export to the state of the chain when it was taken, so
            # the file can be lined up against the trail later.
            "chain_head_seq": head["head_seq"],
        },
    )
    await db.commit()

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return StreamingResponse(
        io.BytesIO(buf.getvalue().encode("utf-8")),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="audit-events-{stamp}.csv"',
            "Cache-Control": "no-store",
            "X-Audit-Export-Rows": str(len(rows)),
            "X-Audit-Chain-Head": str(head["head_seq"]),
        },
    )


@router.get("/chain", response_model=ChainStatus)
async def chain_status(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(get_current_user),
):
    """Cheap status for the header badge: the head, no rehashing."""
    head = await audit.verify.chain_head(db)
    return ChainStatus(**head, anchors=await audit.anchor.check_anchors(db))


@router.post("/verify", response_model=VerifyResult)
async def verify(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Recompute the whole chain.

    Scans every row, so it is a POST rather than a GET -- it is an action
    with a cost, not a cheap read, and it is itself recorded. Verifying the
    trail is exactly the sort of thing that should appear in the trail.
    """
    _require_full_read(current_user)

    result = await audit.verify.verify_chain(db)
    anchors = await audit.anchor.check_anchors(db)

    await audit.record(
        db, "audit.chain.verified",
        outcome=audit.OUTCOME_SUCCESS if result.ok else audit.OUTCOME_FAILURE,
        detail={
            "events_checked": result.events_checked,
            "head_seq": result.head_seq,
            "first_break_seq": result.first_break_seq,
            "anchors_ok": anchors.get("ok"),
        },
    )
    await db.commit()

    return VerifyResult(
        **result.as_dict(), proves=PROVES, does_not_prove=DOES_NOT_PROVE,
        anchors=anchors,
    )


@router.post("/anchor")
async def write_anchor(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Publish the current head outside the database."""
    _require_full_read(current_user)
    record = await audit.anchor.write_anchor(db)
    await audit.record(
        db, "audit.chain.anchored",
        detail={k: v for k, v in record.items() if k != "head_hash"},
    )
    await db.commit()
    return record

"""Compliance posture: runs, findings and the check catalogue.

Mounted under the audit section because the two answer halves of the same
question — "who changed it" and "is it configured correctly" — and a report
is drawn from both.
"""
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import AUDIT_READ_ROLES, get_current_user
from app.compliance.policy import load_policy
from app.compliance.registry import (
    SEVERITIES, SEVERITY_ORDER, checks_version, load_checks,
)
from app.compliance.runner import run_compliance
from app.core.database import get_db
from app.models.compliance import (
    ComplianceFinding, ComplianceRun, ComplianceWaiver,
)
from app.models.user import User
from app.schemas.compliance import (
    CheckCatalogue,
    WaiverSummary,
    CheckOut,
    ComplianceFindingOut,
    ComplianceRunOut,
    TrendPoint,
    WaiverCreate,
    WaiverOut,
    WaiverRevoke,
)

log = logging.getLogger("nms.compliance")

router = APIRouter(prefix="/audit/compliance", tags=["compliance"])

# Operators are included: they are the people who fix what the report finds,
# and a finding they cannot see is a finding nobody acts on. read-only is
# not, because the findings name the accounts and credentials that are weak
# -- USER-01's message says which account still has the seeded password.
READ_ROLES = (*AUDIT_READ_ROLES, "operator")

# Ordered in SQL, not in Python after the fact. Sorting a page that LIMIT
# has already chosen only orders that arbitrary page -- on a large run the
# critical findings can be left out of it entirely, which is the one thing
# a "worst first" list must never do.
_SEVERITY_RANK = case(
    {s: i for i, s in enumerate(SEVERITIES)},
    value=ComplianceFinding.severity, else_=len(SEVERITIES),
)
_STATUS_RANK = case(
    {"error": 0, "fail": 1, "warn": 2, "skip": 3, "pass": 4},
    value=ComplianceFinding.status, else_=9,
)
_WORST_FIRST = (
    _SEVERITY_RANK, _STATUS_RANK,
    ComplianceFinding.check_id, ComplianceFinding.object_label,
)


def _require_read(user: User) -> None:
    if user.role not in READ_ROLES or user.restricted:
        raise HTTPException(
            status_code=403,
            detail="Compliance results require the operator, auditor or admin role",
        )


def _actor_for(user: User) -> audit.AuditActor:
    """Attribute explicitly rather than leaning on the ambient actor.

    `get_current_user` binds the request's actor for the flush listener, so
    the contextvar is always right in production. It is passed by hand here
    anyway, for the one field in this feature where attribution carries the
    most weight: a waiver is a named person accepting a risk, and the event
    saying who approved it must agree with the `approved_by` on the row by
    construction, not by both happening to read the same variable.
    """
    return audit.AuditActor(
        type=audit.ACTOR_USER, id=user.id, name=user.username,
    )


async def _with_waivers(db: AsyncSession, rows) -> list[ComplianceFindingOut]:
    """Attach the justification to each waived finding.

    One query for the referenced waivers rather than a join, because the
    join would be against the live waiver table and only the stored
    `waiver_id` is historically correct -- the row it points at carries the
    reason, which does not change.
    """
    out = [ComplianceFindingOut.model_validate(r) for r in rows]
    ids = {r.waiver_id for r in rows if r.waiver_id is not None}
    if not ids:
        return out

    waivers = {
        w.id: w for w in (
            await db.execute(
                select(ComplianceWaiver).where(ComplianceWaiver.id.in_(ids))
            )
        ).scalars().all()
    }
    for finding in out:
        waiver = waivers.get(finding.waiver_id)
        if waiver is not None:
            finding.waiver = WaiverSummary(
                id=waiver.id, reason=waiver.reason,
                approved_by=waiver.approved_by, approved_at=waiver.approved_at,
                expires_at=waiver.expires_at,
            )
    return out


def _require_run(user: User) -> None:
    if user.role not in AUDIT_READ_ROLES or user.restricted:
        raise HTTPException(
            status_code=403,
            detail="Running the checks requires the admin or auditor role",
        )


@router.get("/runs", response_model=list[ComplianceRunOut])
async def list_runs(
    limit: int = Query(30, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_read(current_user)
    rows = (
        await db.execute(
            select(ComplianceRun).order_by(ComplianceRun.id.desc()).limit(limit)
        )
    ).scalars().all()
    return rows


@router.post("/runs", response_model=ComplianceRunOut, status_code=201)
async def trigger_run(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Evaluate every enabled check now.

    Synchronous: a full run over a thousand devices is a few seconds because
    the checks read one snapshot rather than querying per device, so pushing
    it to a background task would add a polling endpoint and a progress UI
    to save nothing.
    """
    _require_run(current_user)
    try:
        return await run_compliance(db, trigger="api", actor_name=current_user.username)
    except Exception as exc:
        log.exception("compliance: run failed")
        raise HTTPException(
            status_code=500,
            detail=f"The compliance run could not be completed: {type(exc).__name__}",
        ) from exc


@router.get("/runs/latest", response_model=ComplianceRunOut)
async def latest_run(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_read(current_user)
    run = (
        await db.execute(
            select(ComplianceRun)
            .where(ComplianceRun.finished_at.isnot(None))
            .order_by(ComplianceRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=404, detail="No compliance run has been made yet")
    return run


@router.get("/runs/{run_id}/findings", response_model=list[ComplianceFindingOut])
async def run_findings(
    run_id: int,
    status: str | None = Query(None, pattern="^(pass|fail|warn|error|skip)$"),
    severity: str | None = Query(None, pattern="^(critical|high|medium|low|info)$"),
    check_id: str | None = None,
    object_type: str | None = None,
    object_id: str | None = None,
    tag: str | None = Query(None, description="Control reference, e.g. 'CIS 1.1'"),
    limit: int = Query(500, ge=1, le=5000),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_read(current_user)
    exists = (
        await db.execute(select(ComplianceRun.id).where(ComplianceRun.id == run_id))
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=404, detail="Compliance run not found")

    stmt = select(ComplianceFinding).where(ComplianceFinding.run_id == run_id)
    if status:
        stmt = stmt.where(ComplianceFinding.status == status)
    if severity:
        stmt = stmt.where(ComplianceFinding.severity == severity)
    if check_id:
        stmt = stmt.where(ComplianceFinding.check_id == check_id)
    if object_type:
        stmt = stmt.where(ComplianceFinding.object_type == object_type)
    if object_id:
        stmt = stmt.where(ComplianceFinding.object_id == str(object_id))
    if tag:
        stmt = stmt.where(ComplianceFinding.tags.any(tag))

    rows = (
        await db.execute(stmt.order_by(*_WORST_FIRST).limit(limit))
    ).scalars().all()
    return await _with_waivers(db, rows)


@router.get("/objects/{object_type}/{object_id}/findings",
            response_model=list[ComplianceFindingOut])
async def object_findings(
    object_type: str,
    object_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Every open finding against one device, from the newest run.

    Backs the compliance panel on the device page: an operator looking at a
    box should be able to see what it fails without going to find the run.
    """
    _require_read(current_user)
    latest = (
        await db.execute(
            select(ComplianceRun.id)
            .where(ComplianceRun.finished_at.isnot(None))
            .order_by(ComplianceRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest is None:
        return []

    rows = (
        await db.execute(
            select(ComplianceFinding)
            .where(ComplianceFinding.run_id == latest)
            .where(ComplianceFinding.object_type == object_type)
            .where(ComplianceFinding.object_id == str(object_id))
            .order_by(*_WORST_FIRST)
        )
    ).scalars().all()
    return await _with_waivers(db, rows)


@router.get("/checks", response_model=CheckCatalogue)
async def list_checks(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """The rule set as configured right now.

    Exposed so the report can state what was measured and the UI can show
    what a check means without the explanation living in two places.
    """
    _require_read(current_user)
    policy = load_policy()
    registry = load_checks()
    checks = [
        CheckOut(
            id=spec.id, title=spec.title,
            severity=policy.severity_for(spec.id, spec.severity),
            scope=spec.scope, expected=spec.expected, rationale=spec.rationale,
            tags=policy.tags_for(spec.id, spec.tags),
            enabled=policy.enabled(spec.id),
        )
        for spec in sorted(registry.values(),
                           key=lambda s: (SEVERITY_ORDER.get(s.severity, 99), s.id))
    ]
    return CheckCatalogue(
        checks=checks,
        checks_version=checks_version(policy.as_dict()),
        policy_source=policy.source,
        settings=policy.settings,
    )


@router.get("/trend", response_model=list[TrendPoint])
async def trend(
    limit: int = Query(30, ge=2, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Pass rate over recent runs, oldest first.

    Each point says whether it is comparable with the newest run. A run made
    under a different checks_version measured different rules, and charting
    it as a continuous line would show a tightened threshold as the estate
    degrading.
    """
    _require_read(current_user)
    rows = (
        await db.execute(
            select(ComplianceRun)
            .where(ComplianceRun.finished_at.isnot(None))
            .order_by(ComplianceRun.id.desc())
            .limit(limit)
        )
    ).scalars().all()
    if not rows:
        return []
    newest_version = rows[0].checks_version
    return [
        TrendPoint(
            run_id=r.id, started_at=r.started_at, checks_version=r.checks_version,
            checks_passing=r.checks_passing, checks_warning=r.checks_warning,
            checks_failing=r.checks_failing, checks_waived=r.checks_waived,
            count_fail=r.count_fail, count_warn=r.count_warn,
            comparable=(r.checks_version == newest_version),
        )
        for r in reversed(rows)
    ]


# ───────────────────────────────── waivers ─────────────────────────────────


def _waiver_out(waiver: ComplianceWaiver, now: datetime) -> WaiverOut:
    expired = bool(waiver.expires_at and waiver.expires_at <= now)
    days = None
    if waiver.expires_at is not None:
        days = (waiver.expires_at - now).days
    return WaiverOut(
        id=waiver.id, check_id=waiver.check_id,
        object_type=waiver.object_type, object_id=waiver.object_id,
        object_label=waiver.object_label, reason=waiver.reason,
        approved_by=waiver.approved_by, approved_at=waiver.approved_at,
        expires_at=waiver.expires_at, revoked_at=waiver.revoked_at,
        revoked_by=waiver.revoked_by, revoke_reason=waiver.revoke_reason,
        active=waiver.is_active(now), expired=expired, days_until_expiry=days,
    )


@router.get("/waivers", response_model=list[WaiverOut])
async def list_waivers(
    include_revoked: bool = Query(
        True, description="Revoked waivers are part of the record and shown by default"
    ),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require_read(current_user)
    stmt = select(ComplianceWaiver)
    if not include_revoked:
        stmt = stmt.where(ComplianceWaiver.revoked_at.is_(None))
    rows = (
        await db.execute(stmt.order_by(ComplianceWaiver.id.desc()))
    ).scalars().all()
    now = datetime.now(timezone.utc)
    return [_waiver_out(w, now) for w in rows]


@router.post("/waivers", response_model=WaiverOut, status_code=201)
async def create_waiver(
    body: WaiverCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Accept a finding, with a name against it and an end date.

    Approving a waiver is a privileged act -- it is the difference between
    a report that says "failing" and one that says "accepted" -- so it needs
    the admin or auditor role, and it is recorded in the audit trail.
    """
    _require_run(current_user)

    registry = load_checks()
    if body.check_id not in registry:
        raise HTTPException(
            status_code=400, detail=f"No such check: {body.check_id}"
        )
    reason = (body.reason or "").strip()
    if len(reason) < 10:
        # A waiver with no stated reason is indistinguishable from switching
        # the check off, except that it looks like a decision.
        raise HTTPException(
            status_code=400,
            detail="A waiver needs a reason of at least 10 characters — it is "
                   "the part an auditor reads.",
        )

    now = datetime.now(timezone.utc)
    if body.expires_at is None and not body.acknowledge_no_expiry:
        raise HTTPException(
            status_code=400,
            detail="This waiver has no expiry date. An open-ended waiver is a "
                   "permanent silent exception; set expires_at, or resend with "
                   "acknowledge_no_expiry to accept that.",
        )
    if body.expires_at is not None and body.expires_at <= now:
        raise HTTPException(
            status_code=400, detail="The expiry date is already in the past."
        )

    waiver = ComplianceWaiver(
        check_id=body.check_id,
        object_type=body.object_type,
        object_id=str(body.object_id) if body.object_id is not None else None,
        object_label=body.object_label,
        reason=reason,
        approved_by=current_user.username,
        approved_at=now,
        expires_at=body.expires_at,
    )
    db.add(waiver)
    await db.flush()

    await audit.record(
        db, "compliance.waiver.create",
        actor=_actor_for(current_user),
        object_type="compliance_waiver", object_id=waiver.id,
        object_label=f"{waiver.check_id} / {waiver.object_label or 'all objects'}",
        detail={
            "check_id": waiver.check_id,
            "scope": waiver.object_label or "every object this check reports",
            "reason": reason,
            "expires_at": waiver.expires_at.isoformat() if waiver.expires_at else None,
            "open_ended": waiver.expires_at is None,
        },
    )
    await db.commit()
    await db.refresh(waiver)
    return _waiver_out(waiver, now)


@router.post("/waivers/{waiver_id}/revoke", response_model=WaiverOut)
async def revoke_waiver(
    waiver_id: int,
    body: WaiverRevoke,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Withdraw an acceptance.

    Revoked, not deleted, and there is no delete endpoint anywhere. Who
    accepted which risk and who later withdrew it is the record an auditor
    asks for; removing the row would destroy it, and would orphan the
    justification on findings that issued reports already describe as
    accepted.
    """
    _require_run(current_user)
    waiver = (
        await db.execute(
            select(ComplianceWaiver).where(ComplianceWaiver.id == waiver_id)
        )
    ).scalar_one_or_none()
    if waiver is None:
        raise HTTPException(status_code=404, detail="Waiver not found")
    if waiver.revoked_at is not None:
        raise HTTPException(status_code=409, detail="This waiver is already revoked")

    reason = (body.reason or "").strip()
    if len(reason) < 5:
        raise HTTPException(
            status_code=400, detail="Give a reason for revoking the waiver."
        )

    now = datetime.now(timezone.utc)
    waiver.revoked_at = now
    waiver.revoked_by = current_user.username
    waiver.revoke_reason = reason

    await audit.record(
        db, "compliance.waiver.revoke",
        actor=_actor_for(current_user),
        object_type="compliance_waiver", object_id=waiver.id,
        object_label=f"{waiver.check_id} / {waiver.object_label or 'all objects'}",
        detail={
            "check_id": waiver.check_id,
            "originally_approved_by": waiver.approved_by,
            "reason": reason,
            "note": "The finding returns at the next run.",
        },
    )
    await db.commit()
    await db.refresh(waiver)
    return _waiver_out(waiver, now)

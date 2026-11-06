"""Executing the check set and persisting the result."""
import logging
import time
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.compliance.context import build_snapshot
from app.compliance.policy import load_policy
from app.compliance.registry import SEVERITY_ORDER, Finding, checks_version, load_checks
from app.models.compliance import (
    ComplianceFinding, ComplianceRun, ComplianceWaiver,
)

log = logging.getLogger("nms.compliance")

# Worst-first, for rolling a check's findings up to one verdict.
# Worst first. `waived` ranks below warn and above skip: it is a failure
# somebody has signed for, so it must not count towards a check failing,
# and it must not read as clean either.
_STATUS_RANK = {"error": 0, "fail": 1, "warn": 2, "waived": 3, "skip": 4, "pass": 5}

OPEN_STATUSES = ("fail", "warn", "error", "waived")
LISTABLE = ("fail", "warn")
WAIVABLE = ("fail", "warn")


def _key(check_id: str, object_type, object_id) -> tuple:
    return (check_id, object_type or "", str(object_id) if object_id is not None else "")


def _cap(check_id: str, findings: list[Finding], cap: int) -> list[Finding]:
    """List at most `cap` objects per status, then say how many more there are.

    A check that matches most of the estate -- 1016 untyped devices, 470
    hosts with no agent -- produces a finding list nobody reads and a total
    at the top of the report that drowns the handful of findings that
    matter. Capping keeps the report legible; the summary row keeps it
    honest, because the true total is stated rather than quietly dropped.

    Capped per status, so a check reporting both failures and warnings does
    not have its failures pushed out by its warnings. Order is by object
    label, so two runs over an unchanged estate list the same objects.
    """
    if len(findings) <= cap:
        return findings

    by_status: dict[str, list[Finding]] = {}
    for finding in findings:
        by_status.setdefault(finding.status, []).append(finding)

    out: list[Finding] = []
    for status, group in by_status.items():
        if status not in LISTABLE or len(group) <= cap:
            out.extend(group)
            continue
        group.sort(key=lambda f: (str(f.object_label or ""), str(f.object_id or "")))
        listed, hidden = group[:cap], group[cap:]
        out.extend(listed)
        out.append(Finding(
            status=status,
            object_type="estate",
            object_label=f"{len(group)} objects affected",
            observed={
                "affected": len(group),
                "listed": len(listed),
                "not_listed": len(hidden),
                "cap": cap,
            },
            message=(
                f"{check_id} matched {len(group)} objects; the first "
                f"{len(listed)} are listed individually and {len(hidden)} "
                f"more are not. Raise settings.max_findings_per_check to "
                f"list more."
            ),
        ))
    return out


async def _active_waivers(db: AsyncSession, at) -> dict[tuple, ComplianceWaiver]:
    """Waivers in force right now, keyed for exact and blanket matching.

    Resolved once per run and applied as the findings are written. Never
    joined at read time: a waiver approved today must not silently change
    what a report issued last month said, and the only way to guarantee
    that is to store the decision on the row at the moment it was made.
    """
    rows = (
        await db.execute(
            select(ComplianceWaiver).where(ComplianceWaiver.revoked_at.is_(None))
        )
    ).scalars().all()

    index: dict[tuple, ComplianceWaiver] = {}
    for waiver in rows:
        if not waiver.is_active(at):
            continue        # expired; the finding comes back, which is the point
        key = (waiver.check_id,
               waiver.object_type or "",
               waiver.object_id or "")
        # Narrowest wins is not a concern here: an exact-object waiver and a
        # blanket one for the same check both say "accepted", and the lookup
        # tries the exact key first.
        index[key] = waiver
    return index


def _match_waiver(index, check_id, object_type, object_id):
    exact = index.get(
        (check_id, object_type or "",
         str(object_id) if object_id is not None else "")
    )
    if exact is not None:
        return exact
    # A waiver with no object covers every object the check reports.
    return index.get((check_id, "", ""))


def _apply_waivers(check_id: str, findings: list[Finding], index) -> list[Finding]:
    """Mark accepted findings before anything else looks at them.

    Ordering matters: capping has to see the statuses a waiver produced, or
    a check with sixty waived failures would still cap at fifty and emit a
    summary claiming sixty objects are affected -- counting risks somebody
    has already signed for.
    """
    if not index:
        return findings
    for finding in findings:
        if finding.status not in WAIVABLE:
            continue
        waiver = _match_waiver(
            index, check_id, finding.object_type, finding.object_id
        )
        if waiver is None:
            continue
        finding.waiver = waiver
        finding.status = "waived"
    return findings


async def _previous_first_seen(db: AsyncSession) -> dict[tuple, int]:
    """Where each still-open finding was first seen, from the latest run.

    Carried forward rather than recomputed from history: it turns "12 open
    findings" into "three of them have been open since March", which is the
    question that actually gets asked. Reading only the previous run keeps
    this one query regardless of how many runs exist.
    """
    latest = (
        await db.execute(
            select(ComplianceRun.id)
            .where(ComplianceRun.finished_at.isnot(None))
            .order_by(ComplianceRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if latest is None:
        return {}

    rows = (
        await db.execute(
            select(
                ComplianceFinding.check_id,
                ComplianceFinding.object_type,
                ComplianceFinding.object_id,
                ComplianceFinding.first_seen_run_id,
            )
            .where(ComplianceFinding.run_id == latest)
            .where(ComplianceFinding.status.in_(OPEN_STATUSES))
        )
    ).all()
    return {
        _key(check_id, object_type, object_id): first_seen
        for check_id, object_type, object_id, first_seen in rows
        if first_seen is not None
    }


async def run_compliance(
    db: AsyncSession, *, trigger: str = "manual", actor_name: str | None = None
) -> ComplianceRun:
    """Evaluate every enabled check and store the result.

    One check failing must never cost the other twenty-six: an exception is
    caught, recorded as an `error` finding against that check, and the run
    continues. A run that aborts halfway produces a report that looks clean
    in the areas it never reached, which is worse than one that says plainly
    that a check broke.
    """
    policy = load_policy()
    checks = load_checks()
    version = checks_version(policy.as_dict())
    actor = actor_name or audit.current_actor().name

    run = ComplianceRun(
        started_at=datetime.now(timezone.utc),
        trigger=trigger,
        actor_name=actor[:100],
        checks_version=version,
    )
    db.add(run)
    await db.flush()

    cap = int(policy.get("max_findings_per_check", 50))
    carried = await _previous_first_seen(db)
    waivers = await _active_waivers(db, run.started_at)
    snapshot = await build_snapshot(db, policy)
    run.devices_evaluated = len(snapshot.devices)

    rows: list[ComplianceFinding] = []
    counts = {"pass": 0, "fail": 0, "warn": 0, "error": 0, "skip": 0, "waived": 0}
    # Per-check outcome, which is the headline a person should read. "Eight
    # checks failing" is actionable; "1027 findings" is a number that goes
    # up when the estate gets bigger and tells nobody what to do.
    check_status: dict[str, str] = {}
    started = time.monotonic()

    for check_id in sorted(checks):
        spec = checks[check_id]
        severity = policy.severity_for(check_id, spec.severity)
        tags = policy.tags_for(check_id, spec.tags)

        def emit(finding: Finding):
            status = finding.status
            waiver = finding.waiver
            counts[status] = counts.get(status, 0) + 1
            worst = check_status.get(check_id)
            if worst is None or _STATUS_RANK[status] < _STATUS_RANK[worst]:
                check_status[check_id] = status
            key = _key(check_id, finding.object_type, finding.object_id)
            rows.append(ComplianceFinding(
                run_id=run.id,
                check_id=check_id,
                title=spec.title,
                severity=finding.severity or severity,
                status=status,
                object_type=finding.object_type,
                object_id=str(finding.object_id) if finding.object_id is not None else None,
                object_label=(finding.object_label or None),
                observed=finding.observed or {},
                expected=spec.expected[:500],
                message=finding.message,
                tags=tags,
                waiver_id=waiver.id if waiver is not None else None,
                first_seen_run_id=(
                    carried.get(key, run.id) if status in OPEN_STATUSES else None
                ),
            ))

        if not policy.enabled(check_id):
            # Recorded as skipped, not omitted. A check that is switched off
            # and a check that passed must never look the same in a report.
            emit(Finding(
                status="skip", object_type="check", object_label=spec.title,
                observed={"enabled": False},
                message=f"{check_id} is disabled in {policy.source}.",
            ))
            continue

        try:
            findings = await spec.fn(snapshot)
        except Exception as exc:
            log.exception("compliance: %s raised", check_id)
            emit(Finding(
                status="error", object_type="check", object_label=spec.title,
                observed={"exception": type(exc).__name__, "detail": str(exc)[:300]},
                message=(
                    f"{check_id} could not be evaluated: {type(exc).__name__}. "
                    f"Its result is unknown — treat it as unchecked, not as passing."
                ),
            ))
            continue

        if not findings:
            emit(Finding(
                status="pass", object_type=None, object_label=None,
                observed={}, message=None,
            ))
            continue

        findings = _apply_waivers(check_id, findings, waivers)
        for finding in _cap(check_id, findings, cap):
            emit(finding)

    db.add_all(rows)

    run.checks_evaluated = len(checks)
    run.checks_failing = sum(
        1 for v in check_status.values() if v in ("fail", "error")
    )
    run.checks_warning = sum(1 for v in check_status.values() if v == "warn")
    run.checks_waived = sum(1 for v in check_status.values() if v == "waived")
    run.checks_passing = sum(1 for v in check_status.values() if v == "pass")
    run.count_pass = counts["pass"]
    run.count_fail = counts["fail"]
    run.count_warn = counts["warn"]
    run.count_error = counts["error"]
    run.count_skip = counts["skip"]
    run.count_waived = counts["waived"]
    run.chain_head_seq = snapshot.chain.get("head_seq")
    run.chain_head_hash = snapshot.chain.get("head_hash")
    run.finished_at = datetime.now(timezone.utc)
    run.notes = f"policy: {policy.source}"

    await audit.record(
        db, "compliance.run",
        object_type="compliance_run", object_id=run.id,
        object_label=f"{counts['fail']} failing, {counts['warn']} warnings",
        outcome=audit.OUTCOME_SUCCESS if counts["error"] == 0 else audit.OUTCOME_FAILURE,
        detail={
            "trigger": trigger,
            "checks_version": version,
            "checks": len(checks),
            "devices": len(snapshot.devices),
            "counts": counts,
            "checks_failing": run.checks_failing,
            "checks_warning": run.checks_warning,
            "checks_waived": run.checks_waived,
            "checks_passing": run.checks_passing,
            "waivers_applied": counts["waived"],
            "duration_seconds": round(time.monotonic() - started, 2),
        },
    )

    await db.commit()
    await db.refresh(run)
    return run


def severity_rank(severity: str) -> int:
    return SEVERITY_ORDER.get(severity, len(SEVERITY_ORDER))

"""Issuing, listing, downloading and verifying reports."""
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import AUDIT_READ_ROLES, get_current_user
from app.core.database import get_db
from app.models.device import Device
from app.models.report import Report
from app.models.subnet_group import SubnetGroup
from app.models.user import User
from app.reports import service
from app.reports.data import ALL_SECTIONS, SECTIONS_FOR_KIND
from app.reports.render import EXTENSIONS, MEDIA_TYPES
from app.schemas.report import ReportCreate, ReportOut, ReportVerify

log = logging.getLogger("nms.reports")

router = APIRouter(prefix="/audit/reports", tags=["reports"])

PROVES = (
    "The file on disk is byte-for-byte the one recorded when this report "
    "was issued."
)
DOES_NOT_PROVE = (
    "That the report's contents were correct, or that the audit trail "
    "behind it is complete. The report's own attestation section covers "
    "the trail; this only covers the file."
)


def _require(user: User) -> None:
    # Reports aggregate credential weaknesses, account names, source
    # addresses and the full device roster into one portable file. That is
    # a higher concentration than any single page in the UI, so issuing and
    # reading them is admin or auditor only, and not for an auditor limited to
    # its groups, since a report covers the whole estate.
    if user.role not in AUDIT_READ_ROLES or user.restricted:
        raise HTTPException(
            status_code=403,
            detail="Reports require the admin or auditor role",
        )


def _out(r: Report) -> ReportOut:
    return ReportOut(
        id=r.id, reference=f"R{r.id:06d}", created_at=r.created_at,
        completed_at=r.completed_at, requested_by=r.requested_by,
        kind=r.kind, fmt=r.fmt, title=r.title,
        period_start=r.period_start, period_end=r.period_end,
        sections=list(r.sections or []), compliance_run_id=r.compliance_run_id,
        status=r.status, error=r.error, file_bytes=r.file_bytes,
        file_sha256=r.file_sha256, chain_head_seq=r.chain_head_seq,
        chain_head_hash=r.chain_head_hash, chain_verified=r.chain_verified,
        anchors_ok=r.anchors_ok, counts=r.counts or {},
        params=dict(r.params or {}),
    )


@router.get("/sections", response_model=list[str])
async def list_sections(
    kind: str = Query("combined"),
    current_user: User = Depends(get_current_user),
):
    """The sections valid for a report of this kind."""
    _require(current_user)
    return list(SECTIONS_FOR_KIND.get(kind, ALL_SECTIONS))


@router.get("", response_model=list[ReportOut])
async def list_reports(
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require(current_user)
    rows = (
        await db.execute(select(Report).order_by(Report.id.desc()).limit(limit))
    ).scalars().all()
    return [_out(r) for r in rows]


@router.post("", response_model=ReportOut, status_code=202)
async def create_report(
    body: ReportCreate,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Request a report. Returns immediately with status `pending`.

    Generation happens in the background: a ninety-day PDF over a large
    trail is not a request-cycle operation, and a request that times out
    halfway leaves a half-written file with nothing to say so.
    """
    _require(current_user)

    # The estate kinds have their own section vocabulary. Offering the
    # compliance sections on a device export would put empty headings in an
    # issued document, and an empty heading reads as "nothing found" rather
    # than "not part of this report".
    allowed = SECTIONS_FOR_KIND.get(body.kind, ALL_SECTIONS)
    sections = body.sections or list(allowed)
    unknown = [s for s in sections if s not in allowed]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown section(s) for a {body.kind} report: "
                   f"{', '.join(unknown)}. Valid: {', '.join(allowed)}",
        )
    if body.period_start and body.period_end and body.period_start >= body.period_end:
        raise HTTPException(status_code=400, detail="The period ends before it starts.")

    params: dict = {}
    device = None
    if body.kind == "device":
        if body.device_id is None:
            raise HTTPException(
                status_code=400,
                detail="A device report needs device_id.",
            )
        device = (await db.execute(
            select(Device).where(Device.id == body.device_id)
        )).scalar_one_or_none()
        # Checked now rather than in the background task: a 404 the caller
        # can act on beats a report row that goes to `failed` a minute later
        # with the same information buried in it.
        if device is None:
            raise HTTPException(status_code=404, detail="Device not found")
        params["device_id"] = device.id
    elif body.kind == "estate" and body.filters is not None:
        params = body.filters.model_dump(exclude_none=True)
        if body.filters.group_id is not None:
            # By name, so the document still says what it covered if the group
            # is later renamed or deleted.
            group = await db.get(SubnetGroup, body.filters.group_id)
            if group is None:
                raise HTTPException(status_code=404, detail="Group not found")
            params["group_name"] = group.name

    now = datetime.now(timezone.utc)
    default_titles = {
        "activity": "Audit activity report",
        "compliance": "Compliance report",
        "combined": "Audit and compliance report",
        "estate": "Device estate report",
        "daily_summary": "Daily infrastructure summary",
    }
    if body.kind == "device":
        default_titles["device"] = (
            f"Device record \u2014 {device.label}"
        )
    title = (body.title or "").strip() or default_titles[body.kind]

    report = Report(
        created_at=now, requested_by=current_user.username,
        kind=body.kind, fmt=body.fmt, title=title[:255],
        period_start=body.period_start, period_end=body.period_end,
        sections=sections, compliance_run_id=body.compliance_run_id,
        params=params,
        status="pending",
    )
    db.add(report)
    await db.commit()
    await db.refresh(report)

    background.add_task(service.generate, report.id)
    return _out(report)


@router.get("/{report_id}", response_model=ReportOut)
async def get_report(
    report_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    _require(current_user)
    report = (
        await db.execute(select(Report).where(Report.id == report_id))
    ).scalar_one_or_none()
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    return _out(report)


@router.get("/{report_id}/verify", response_model=ReportVerify)
async def verify_report(
    report_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Re-hash the stored file against the checksum recorded at issue."""
    _require(current_user)
    report = (
        await db.execute(select(Report).where(Report.id == report_id))
    ).scalar_one_or_none()
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")

    result = service.verify_file(report)
    return ReportVerify(
        report_id=report.id, proves=PROVES, does_not_prove=DOES_NOT_PROVE,
        **result,
    )


@router.get("/{report_id}/download")
async def download_report(
    report_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Serve the stored file, after checking it is still the one issued."""
    _require(current_user)
    report = (
        await db.execute(select(Report).where(Report.id == report_id))
    ).scalar_one_or_none()
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    if report.status != "ready":
        raise HTTPException(
            status_code=409,
            detail=f"This report is {report.status}."
                   + (f" {report.error}" if report.error else ""),
        )

    check = service.verify_file(report)
    if not check["ok"]:
        # Refused rather than served with a warning. A document handed over
        # as evidence must not be one the system already knows has changed.
        raise HTTPException(status_code=409, detail=check["reason"])

    path = service.BACKEND_ROOT / report.file_path
    await audit.record(
        db, "report.download",
        object_type="report", object_id=report.id, object_label=report.title,
        detail={"format": report.fmt, "sha256": report.file_sha256,
                "bytes": report.file_bytes},
    )
    await db.commit()

    return FileResponse(
        path,
        media_type=MEDIA_TYPES[report.fmt],
        filename=f"R{report.id:06d}-{report.title[:48].replace(' ', '-')}"
                 f".{EXTENSIONS[report.fmt]}",
        headers={"Cache-Control": "no-store",
                 "X-Report-SHA256": report.file_sha256 or ""},
    )

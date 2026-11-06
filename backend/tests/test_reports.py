"""Phase 5 exit condition.

  * an issued report can be retrieved later
  * its integrity can be checked
  * its findings match the saved run

Plus the anchor protections, which are the other half of Phase 5: a chain
cannot detect its own truncation, so the head is published somewhere this
host cannot reach back into.
"""
import hashlib
import json
import zipfile
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api.routes.reports import (
    create_report, download_report, get_report, list_reports, verify_report,
)
from app.compliance.runner import run_compliance
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.compliance import ComplianceFinding
from app.models.device import Device
from app.models.report import Report
from app.models.user import User
from app.reports import service
from app.schemas.report import ReportCreate

ADMIN = User(id=1, username="auditor-anne", role="admin",
             is_active=True, hashed_password="x")
OPERATOR = User(id=2, username="opal", role="operator",
                is_active=True, hashed_password="x")


class _Background:
    """Stand-in for FastAPI's BackgroundTasks, run inline so the test can
    assert on the finished artefact rather than poll for it."""

    def __init__(self):
        self.queued = []

    def add_task(self, fn, *args):
        self.queued.append((fn, args))


@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            db.add_all([
                User(username="admin", role="admin", is_active=True,
                     hashed_password=hash_password("admin123")),
                Device(ip_address="10.0.0.1", hostname="core-sw",
                       device_type="switch", location="Rack 1", vendor="Cisco",
                       status="up", snmp_status="off"),
            ])
            await db.commit()
        async with AsyncSessionLocal() as db:
            return await run_compliance(db, trigger="manual", actor_name="t")

    return run(go())


@pytest.fixture(autouse=True)
def report_dir(tmp_path, monkeypatch):
    """Reports must not be written into the working tree during tests."""
    monkeypatch.setattr(service, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(service, "BACKEND_ROOT", tmp_path)
    yield


def _path(run, report_id):
    """The stored file.

    Read from the model, not the API response: ReportOut deliberately omits
    file_path, because a server filesystem path has no business in a
    response body.
    """
    async def go():
        async with AsyncSessionLocal() as db:
            row = (await db.execute(
                select(Report).where(Report.id == report_id)
            )).scalar_one()
            return service.BACKEND_ROOT / row.file_path

    return run(go())


def _issue(run, **kw):
    body = ReportCreate(**kw)
    bg = _Background()

    async def go():
        async with AsyncSessionLocal() as db:
            created = await create_report(body=body, background=bg, db=db,
                                          current_user=kw.pop("user", ADMIN))
        for fn, args in bg.queued:
            await fn(*args)
        async with AsyncSessionLocal() as db:
            return await get_report(report_id=created.id, db=db,
                                    current_user=ADMIN)

    return run(go())


# ─────────────────────── retrievable, with integrity ───────────────────────


@pytest.mark.parametrize("fmt", ["pdf", "csv", "xlsx"])
def test_a_report_is_produced_and_retrievable(run, estate, fmt):
    report = _issue(run, kind="combined", fmt=fmt, title="Phase 5 test report")
    assert report.status == "ready", report.error
    assert report.file_bytes > 0
    assert len(report.file_sha256) == 64

    # Retrievable later, by listing and by id.
    async def go():
        async with AsyncSessionLocal() as db:
            listed = await list_reports(limit=10, db=db, current_user=ADMIN)
            fetched = await get_report(report_id=report.id, db=db,
                                       current_user=ADMIN)
            return listed, fetched

    listed, fetched = run(go())
    assert [r.id for r in listed] == [report.id]
    assert fetched.file_sha256 == report.file_sha256
    assert fetched.reference == f"R{report.id:06d}"


def test_the_stored_file_matches_its_recorded_checksum(run, estate):
    report = _issue(run, kind="combined", fmt="pdf", title="Checksum check")

    async def go():
        async with AsyncSessionLocal() as db:
            return await verify_report(report_id=report.id, db=db,
                                       current_user=ADMIN)

    result = run(go())
    assert result.ok is True
    assert result.sha256 == report.file_sha256
    # The claim is stated narrowly, because "the checksum matches" is read
    # as more than it is.
    assert "byte-for-byte" in result.proves
    assert "were correct" in result.does_not_prove


def test_an_altered_file_is_detected_and_refused(run, estate):
    """The question an evidence pack has to answer months later."""
    report = _issue(run, kind="compliance", fmt="csv", title="Tamper check")

    path = _path(run, report.id)
    path.write_bytes(path.read_bytes() + b"tampered")

    async def go(fn):
        async with AsyncSessionLocal() as db:
            return await fn(report_id=report.id, db=db, current_user=ADMIN)

    result = run(go(verify_report))
    assert result.ok is False
    assert "does not match the checksum" in result.reason
    assert result.recorded_sha256 == report.file_sha256
    assert result.actual_sha256 != report.file_sha256

    # Refused, not served with a warning: a document handed over as
    # evidence must not be one the system already knows has changed.
    with pytest.raises(HTTPException) as exc:
        run(go(download_report))
    assert exc.value.status_code == 409


def test_a_missing_file_is_reported_rather_than_served(run, estate):
    report = _issue(run, kind="compliance", fmt="xlsx", title="Missing file")
    _path(run, report.id).unlink()

    async def go():
        async with AsyncSessionLocal() as db:
            return await verify_report(report_id=report.id, db=db,
                                       current_user=ADMIN)

    result = run(go())
    assert result.ok is False
    assert "missing from disk" in result.reason


# ───────────────── findings match the run they were drawn from ─────────────


def test_the_report_matches_the_saved_run(run, estate):
    """Read from the stored run, not recomputed.

    A report that re-evaluates at generation time would disagree with the
    run it cites, and would change if the estate were fixed in between.
    """
    report = _issue(run, kind="compliance", fmt="csv", title="Fidelity check")
    assert report.compliance_run_id == estate.id

    async def stored():
        async with AsyncSessionLocal() as db:
            return (await db.execute(
                select(ComplianceFinding)
                .where(ComplianceFinding.run_id == estate.id)
            )).scalars().all()

    findings = run(stored())

    path = _path(run, report.id)
    with zipfile.ZipFile(BytesIO(path.read_bytes())) as zf:
        name = next(n for n in zf.namelist() if n.endswith("findings.csv"))
        rows = zf.read(name).decode().strip().splitlines()
        run_rows = zf.read(
            next(n for n in zf.namelist() if n.endswith("compliance_run.csv"))
        ).decode()

    # Every open finding in the run appears in the file.
    open_findings = [f for f in findings
                     if f.status in ("fail", "warn", "error", "waived")]
    assert len(rows) - 1 >= len(open_findings)
    for f in open_findings:
        assert f.check_id in "\n".join(rows)
    assert str(estate.id) in run_rows
    assert estate.checks_version in run_rows


def test_a_report_pins_the_run_it_was_asked_for(run, estate):
    """Not "latest": a report must describe the run it cites, even after a
    newer one exists."""
    async def second_run():
        async with AsyncSessionLocal() as db:
            return await run_compliance(db, trigger="manual", actor_name="t")

    newer = run(second_run())
    assert newer.id != estate.id

    report = _issue(run, kind="compliance", fmt="csv", title="Pinned run",
                    compliance_run_id=estate.id)
    assert report.compliance_run_id == estate.id


def test_the_report_records_the_chain_state_it_was_taken_against(run, estate):
    report = _issue(run, kind="combined", fmt="pdf", title="Attestation")
    assert report.chain_head_seq is not None
    assert len(report.chain_head_hash) == 64
    assert report.chain_verified is True


def test_the_pdf_states_what_verification_does_not_prove(run, estate):
    """A bare green tick invites the one overclaim this cannot support."""
    report = _issue(run, kind="combined", fmt="pdf", title="Limits")
    raw = _path(run, report.id).read_bytes()
    assert raw[:5] == b"%PDF-"
    # The text is compressed inside the PDF, so assert on the data instead.
    async def go():
        async with AsyncSessionLocal() as db:
            from app.reports.data import ALL_SECTIONS, gather
            return await gather(
                db, kind="combined", title="x", generated_by="t",
                period_start=None, period_end=None, sections=list(ALL_SECTIONS),
            )

    data = run(go())
    assert "truncated chain still verifies" in data.attestation["does_not_prove"]


# ──────────────────────── audit and access control ─────────────────────────


def test_issuing_and_downloading_are_both_recorded(run, estate, events):
    report = _issue(run, kind="compliance", fmt="csv", title="Audited report")

    async def go():
        async with AsyncSessionLocal() as db:
            return await download_report(report_id=report.id, db=db,
                                         current_user=ADMIN)

    run(go())
    actions = [e.action for e in events()]
    assert "report.generate" in actions
    assert "report.download" in actions

    issued = next(e for e in events() if e.action == "report.generate")
    assert issued.detail["sha256"] == report.file_sha256
    assert issued.detail["requested_by"] == "auditor-anne"


def test_an_operator_cannot_issue_or_read_reports(run, estate):
    """A report concentrates credential weaknesses, account names and the
    full device roster into one portable file."""
    bg = _Background()

    async def go():
        async with AsyncSessionLocal() as db:
            return await create_report(
                body=ReportCreate(kind="compliance", fmt="pdf"),
                background=bg, db=db, current_user=OPERATOR,
            )

    with pytest.raises(HTTPException) as exc:
        run(go())
    assert exc.value.status_code == 403


def test_an_unknown_section_is_refused(run, estate):
    bg = _Background()

    async def go():
        async with AsyncSessionLocal() as db:
            return await create_report(
                body=ReportCreate(kind="compliance", fmt="pdf",
                                  sections=["summary", "nonsense"]),
                background=bg, db=db, current_user=ADMIN,
            )

    with pytest.raises(HTTPException) as exc:
        run(go())
    assert exc.value.status_code == 400
    assert "nonsense" in exc.value.detail


def test_a_failed_generation_is_marked_failed_not_left_pending(
    run, estate, monkeypatch
):
    """A report stuck on "generating" is indistinguishable from one still
    running, and somebody waits for it."""
    from app.reports import render

    def explode(*a, **kw):
        raise RuntimeError("renderer unavailable")

    monkeypatch.setitem(render.RENDERERS, "pdf", explode)
    report = _issue(run, kind="compliance", fmt="pdf", title="Doomed")
    assert report.status == "failed"
    assert "RuntimeError" in report.error
    assert report.file_sha256 is None

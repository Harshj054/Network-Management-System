"""Issuing a report: generate, store, checksum, record.

A report is produced once and never edited. The row carries the file's
SHA-256 so the document in an evidence pack months later can be shown to
be the one that was issued, and the audit chain state so the reader knows
what the trail looked like behind it.
"""
import hashlib
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.reports.data import gather
from app.reports.render import EXTENSIONS, RENDERERS
from app.models.report import Report

log = logging.getLogger("nms.reports")

BACKEND_ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = Path(os.environ.get("REPORT_DIR", BACKEND_ROOT / "audit_reports"))


def _slug(text: str) -> str:
    keep = [c if c.isalnum() else "-" for c in text.lower()]
    return "".join(keep).strip("-")[:48] or "report"


async def generate(report_id: int) -> None:
    """Build the file for an already-created report row.

    Runs detached from the request, on its own session: a ninety-day PDF
    over a large trail is not a request-cycle operation, and holding the
    caller's transaction open for it would pin a connection for the
    duration.
    """
    from app.core.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        report = (
            await db.execute(select(Report).where(Report.id == report_id))
        ).scalar_one_or_none()
        if report is None:
            log.error("reports: row %s vanished before generation", report_id)
            return

        try:
            data = await gather(
                db,
                kind=report.kind,
                title=report.title,
                generated_by=report.requested_by,
                period_start=report.period_start,
                period_end=report.period_end,
                sections=list(report.sections or []),
                run_id=report.compliance_run_id,
                params=dict(report.params or {}),
            )
            payload = RENDERERS[report.fmt](data, report.id)

            REPORT_DIR.mkdir(parents=True, exist_ok=True, mode=0o750)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            name = f"R{report.id:06d}-{stamp}-{_slug(report.title)}.{EXTENSIONS[report.fmt]}"
            path = REPORT_DIR / name
            path.write_bytes(payload)
            # Readable by the service account only. The file is the evidence
            # pack: it carries device inventory, account names, source
            # addresses and which credentials are weak.
            os.chmod(path, 0o640)

            report.file_path = str(path.relative_to(BACKEND_ROOT))
            report.file_bytes = len(payload)
            report.file_sha256 = hashlib.sha256(payload).hexdigest()
            report.chain_head_seq = data.attestation["head_seq"]
            report.chain_head_hash = data.attestation["head_hash"]
            report.chain_verified = data.attestation["verified"]
            report.anchors_ok = data.attestation["anchors"].get("ok")
            report.counts = data.counts
            if data.run is not None:
                report.compliance_run_id = data.run.id
            report.status = "ready"
            report.completed_at = datetime.now(timezone.utc)

            await audit.record(
                db, "report.generate",
                actor=audit.AuditActor(
                    type=audit.ACTOR_SYSTEM, id=None,
                    name=f"system:reports[{report.requested_by}]"[:100],
                ),
                object_type="report", object_id=report.id,
                object_label=report.title,
                detail={
                    "kind": report.kind, "format": report.fmt,
                    "sections": list(report.sections or []),
                    "bytes": report.file_bytes,
                    "sha256": report.file_sha256,
                    "compliance_run_id": report.compliance_run_id,
                    "chain_head_seq": report.chain_head_seq,
                    "chain_verified": report.chain_verified,
                    "requested_by": report.requested_by,
                },
            )
            await db.commit()
            log.info("reports: R%06d ready (%s, %s bytes)",
                     report.id, report.fmt, report.file_bytes)

        except Exception as exc:
            log.exception("reports: generation failed for %s", report_id)
            await db.rollback()
            # Recorded as failed rather than left pending. A report stuck on
            # "generating" forever is indistinguishable from one still
            # running, and somebody waits for it.
            report = (
                await db.execute(select(Report).where(Report.id == report_id))
            ).scalar_one_or_none()
            if report is not None:
                report.status = "failed"
                report.error = f"{type(exc).__name__}: {exc}"[:2000]
                report.completed_at = datetime.now(timezone.utc)
                await db.commit()


def verify_file(report: Report) -> dict:
    """Re-hash the stored file and compare it with what was recorded.

    The question an evidence pack has to answer months later: is this the
    same document that was issued? Nothing else in the system can answer
    it, because the file lives outside the database.
    """
    if not report.file_path:
        return {"ok": False, "reason": "No file was stored for this report."}
    path = BACKEND_ROOT / report.file_path
    if not path.is_file():
        return {"ok": False, "reason": f"The file is missing from disk: {report.file_path}"}
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != report.file_sha256:
        return {
            "ok": False,
            "reason": "The file on disk does not match the checksum recorded "
                      "when it was issued — it has been replaced or altered.",
            "recorded_sha256": report.file_sha256,
            "actual_sha256": digest,
        }
    return {"ok": True, "sha256": digest, "bytes": path.stat().st_size}

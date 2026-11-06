"""Publishing the chain head outside the database.

A hash chain detects edits, reordering and removal from the middle. It cannot
detect truncation: delete the newest fifty rows and everything that remains
verifies perfectly. The chain has no idea how long it is supposed to be.

An anchor fixes that by recording, outside the table, that the chain had a
particular head at a particular time. Any later state that does not contain
that head is provably missing rows.

The honest limit of this file: it writes to the local filesystem, which is a
genuine control against an application-level compromise or an operator with
SQL access, and no control at all against an attacker who is root on this
host -- they can rewrite the anchors as easily as the table. Closing that gap
needs a target this host cannot retroactively edit (append-only remote log,
object storage with retention lock, a second machine, or signing with a key
held elsewhere). That is Phase 5. Anchoring starts now anyway, because an
anchor file can only attest the period it has been running, and every day
without one is a day that can be truncated silently.

Operator hardening available today, on the current file, as root:
    chattr +a backend/audit_anchors/<file>.jsonl
which makes it append-only for everyone including root until the attribute is
removed -- an action that is itself visible in the audit of the host.
"""
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import anchor_sinks
from app.audit.context import COMPONENT
from app.audit.verify import chain_head, verify_chain
from app.models.audit_event import AuditEvent

log = logging.getLogger("nms.audit.anchor")

BACKEND_ROOT = Path(__file__).resolve().parents[2]
ANCHOR_DIR = Path(os.environ.get("AUDIT_ANCHOR_DIR", BACKEND_ROOT / "audit_anchors"))


def _anchor_file(when: datetime) -> Path:
    return ANCHOR_DIR / f"{when:%Y-%m}.jsonl"


async def write_anchor(db: AsyncSession, *, verify: bool = True) -> dict:
    """Verify the chain, then publish its head. Returns the anchor record."""
    head = await chain_head(db)
    result = await verify_chain(db) if verify else None

    record = {
        "anchored_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        "component": COMPONENT,
        "event_count": head["event_count"],
        "head_seq": head["head_seq"],
        "head_hash": head["head_hash"],
        "verified": None if result is None else result.ok,
        "verify_break_seq": None if result is None else result.first_break_seq,
    }
    # Signed before it is written or shipped, so every copy carries the
    # same signature over the same bytes.
    record = anchor_sinks.sign(record)

    ANCHOR_DIR.mkdir(parents=True, exist_ok=True, mode=0o750)
    path = _anchor_file(datetime.now(timezone.utc))
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, separators=(",", ":")) + "\n")
    try:
        os.chmod(path, 0o640)
    except OSError:
        pass

    # Reported relative to the backend root when it lives there, absolute
    # otherwise -- AUDIT_ANCHOR_DIR is expected to point off this tree once
    # anchors go to protected storage.
    try:
        record["file"] = str(path.relative_to(BACKEND_ROOT))
    except ValueError:
        record["file"] = str(path)
    # Shipping after the local write: a sink that is down must not cost the
    # local anchor, which is still worth having.
    record["sinks"] = anchor_sinks.ship(record)
    return record


def read_anchors() -> list[dict]:
    if not ANCHOR_DIR.exists():
        return []
    out = []
    for path in sorted(ANCHOR_DIR.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                log.warning("audit: unparseable anchor line in %s", path)
    return sorted(out, key=lambda a: a.get("head_seq") or 0)


async def check_anchors(db: AsyncSession) -> dict:
    """Confirm every published head is still present with the same hash.

    This is the truncation test. A chain verification says the rows that are
    there are consistent; this says the rows that were there are still there.
    """
    anchors = read_anchors()
    if not anchors:
        return {
            "anchors": 0, "ok": None, "oldest": None, "newest": None,
            "failures": [],
            "note": "No anchors recorded yet, so truncation cannot be ruled out.",
        }

    failures = []
    unsigned = 0
    for a in anchors:
        signature = anchor_sinks.verify_signature(a)
        if signature is None:
            unsigned += 1
        elif signature is False:
            failures.append({
                "head_seq": a.get("head_seq"), "anchored_at": a.get("anchored_at"),
                "reason": "the anchor's signature does not verify — the entry "
                          "was written by something without the signing key",
            })
        seq, expected = a.get("head_seq"), a.get("head_hash")
        if seq is None or expected is None:
            continue
        found = (
            await db.execute(
                select(AuditEvent.row_hash).where(AuditEvent.seq == seq)
            )
        ).scalar_one_or_none()
        if found is None:
            failures.append({
                "head_seq": seq, "anchored_at": a.get("anchored_at"),
                "reason": "the anchored event is no longer in the table -- "
                          "rows have been removed",
            })
        elif found != expected:
            failures.append({
                "head_seq": seq, "anchored_at": a.get("anchored_at"),
                "reason": "the anchored event's hash has changed -- the row "
                          "was rewritten",
            })

    dated = [a.get("anchored_at") for a in anchors if a.get("anchored_at")]
    protection = anchor_sinks.protection_status()
    return {
        "anchors": len(anchors),
        "ok": not failures,
        "oldest": min(dated) if dated else None,
        "newest": max(dated) if dated else None,
        "failures": failures,
        "unsigned": unsigned,
        "protection": protection,
        "note": protection["summary"],
    }

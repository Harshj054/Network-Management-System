"""Recompute the chain and report the first place it stops agreeing.

Verification reads rows ordered by seq and rebuilds each hash from the
previous one. It tolerates gaps in seq -- a rolled-back transaction burns a
sequence value -- because chain order is defined by prev_hash linkage, not by
the numbers being contiguous. What it does not tolerate is a row whose
prev_hash does not equal its predecessor's row_hash, or whose row_hash does
not match a recomputation of its own content.

What this proves and what it does not:

  proved     any edit to a row's content, any reordering, any row removed
             from the middle, any row inserted into the middle
  not proved removal of the newest N rows -- the remainder still verifies

That last gap is why anchors exist (see `anchor.py`): the head hash is
published outside this database so a truncated tail becomes detectable.
Verification alone is a consistency check, not a completeness check, and the
UI must not present it as the latter.
"""
from dataclasses import asdict, dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.canonical import CANONICAL_FIELDS, GENESIS_HASH, row_hash
from app.models.audit_event import AuditEvent

BATCH = 10_000


@dataclass
class ChainResult:
    ok: bool
    events_checked: int
    head_seq: int | None
    head_hash: str | None
    first_break_seq: int | None = None
    first_break_reason: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


_COLUMNS = tuple(getattr(AuditEvent, f) for f in CANONICAL_FIELDS) + (
    AuditEvent.prev_hash,
    AuditEvent.row_hash,
)


async def verify_chain(db: AsyncSession, batch: int = BATCH) -> ChainResult:
    prev = GENESIS_HASH
    checked = 0
    last_seq: int | None = None
    last_hash: str | None = None
    after = -1

    while True:
        rows = (
            await db.execute(
                select(*_COLUMNS)
                .where(AuditEvent.seq > after)
                .order_by(AuditEvent.seq)
                .limit(batch)
            )
        ).all()
        if not rows:
            break

        for row in rows:
            m = row._mapping
            after = m["seq"]
            checked += 1

            if m["prev_hash"] != prev:
                return ChainResult(
                    ok=False, events_checked=checked,
                    head_seq=last_seq, head_hash=last_hash,
                    first_break_seq=m["seq"],
                    first_break_reason=(
                        "prev_hash does not match the preceding row -- a row "
                        "was removed, inserted or reordered"
                    ),
                )

            payload = {f: m[f] for f in CANONICAL_FIELDS}
            expected = row_hash(prev, payload)
            if expected != m["row_hash"]:
                return ChainResult(
                    ok=False, events_checked=checked,
                    head_seq=last_seq, head_hash=last_hash,
                    first_break_seq=m["seq"],
                    first_break_reason=(
                        "row_hash does not match the row's own content -- the "
                        "row was modified after it was written"
                    ),
                )

            prev = m["row_hash"]
            last_seq, last_hash = m["seq"], m["row_hash"]

    return ChainResult(
        ok=True, events_checked=checked, head_seq=last_seq, head_hash=last_hash
    )


async def chain_head(db: AsyncSession) -> dict:
    """Cheap status for the UI badge: no rehashing, just the current head."""
    row = (
        await db.execute(
            select(AuditEvent.seq, AuditEvent.row_hash, AuditEvent.occurred_at)
            .order_by(AuditEvent.seq.desc())
            .limit(1)
        )
    ).first()
    total = (await db.execute(select(func.count()).select_from(AuditEvent))).scalar_one()
    return {
        "event_count": total,
        "head_seq": row[0] if row else None,
        "head_hash": row[1] if row else None,
        "head_occurred_at": row[2] if row else None,
        "genesis_hash": GENESIS_HASH,
    }

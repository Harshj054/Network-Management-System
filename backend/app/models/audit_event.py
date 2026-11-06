from sqlalchemy import BigInteger, Column, DateTime, Integer, String
from sqlalchemy.dialects.postgresql import CHAR, JSONB

from app.core.database import Base


class AuditEvent(Base):
    """One attributable thing that happened, hash-chained to its predecessor.

    Append-only. There is no update or delete path anywhere in the
    application, and a BEFORE UPDATE OR DELETE trigger on the table rejects
    the attempt even if one were added, so the only way to write here is
    ``app.audit.recorder``.

    Deliberately carries no foreign keys. ``actor_id`` references a user and
    ``object_id`` references whatever was acted on, but as plain values: a
    FK would let ``ON DELETE CASCADE`` erase the trail of a deleted user, and
    ``ON DELETE SET NULL`` would quietly rewrite immutable rows. The
    denormalised ``actor_name`` and ``object_label`` are what make the row
    still legible after its subject is gone, which is exactly the case an
    audit exists to cover.
    """

    __tablename__ = "audit_events"

    # Allocated explicitly from the sequence so the number can be folded into
    # the hash before the row is written. Gaps are expected and legal: a
    # rolled-back transaction consumes a sequence value it never commits, and
    # PostgreSQL sequences make no gap-free promise. Chain order is defined by
    # prev_hash linkage, not by seq being contiguous.
    seq = Column(BigInteger, primary_key=True, autoincrement=True)

    occurred_at = Column(DateTime(timezone=True), nullable=False)

    actor_type = Column(String(16), nullable=False)      # user | system | anonymous
    actor_id = Column(Integer, nullable=True)
    actor_name = Column(String(100), nullable=False)
    source_ip = Column(String(45), nullable=True)
    user_agent = Column(String(255), nullable=True)

    action = Column(String(64), nullable=False)          # device.update, auth.login.failed
    object_type = Column(String(32), nullable=True)
    object_id = Column(String(64), nullable=True)        # text: IPs and names work as keys
    object_label = Column(String(255), nullable=True)
    outcome = Column(String(16), nullable=False)         # success | failure | denied

    # Redacted before/after values and event-specific context. Built from a
    # per-model allowlist in app.audit.redaction, never by dumping a row.
    detail = Column(JSONB, nullable=False, server_default="{}")

    prev_hash = Column(CHAR(64), nullable=False)
    row_hash = Column(CHAR(64), nullable=False)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<AuditEvent seq={self.seq} {self.action} by {self.actor_name}>"

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Integer, String, Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.core.database import Base


class Report(Base):
    """An issued document, and the evidence that it is the one that was issued.

    Reports are immutable. Regenerating produces a new row and a new file,
    because the point of an issued report is that it says what it said on
    the day it was issued — a report that can be edited in place is a draft
    with a date on it.

    The row carries the file's SHA-256 and the audit chain state the report
    was drawn against. Together those answer the two questions asked of any
    evidence pack months later: is this the same file, and what was the
    trail's state when it was taken.
    """

    __tablename__ = "reports"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime(timezone=True), nullable=False,
                        default=lambda: datetime.now(timezone.utc))
    completed_at = Column(DateTime(timezone=True), nullable=True)

    requested_by = Column(String(100), nullable=False)
    kind = Column(String(16), nullable=False)
    # activity|compliance|combined|estate|device
    fmt = Column(String(8), nullable=False)          # pdf|csv|xlsx|xml
    title = Column(String(255), nullable=False)

    period_start = Column(DateTime(timezone=True), nullable=True)
    period_end = Column(DateTime(timezone=True), nullable=True)
    sections = Column(ARRAY(String(32)), nullable=False, server_default="{}")

    # The run this report's compliance half was drawn from. Pinned, not
    # "latest": a report regenerated next month must not quietly describe a
    # different estate.
    compliance_run_id = Column(
        Integer, ForeignKey("compliance_runs.id", ondelete="SET NULL"), nullable=True
    )

    status = Column(String(16), nullable=False, default="pending")  # pending|ready|failed
    error = Column(Text, nullable=True)

    file_path = Column(String(500), nullable=True)
    file_bytes = Column(Integer, nullable=True)
    file_sha256 = Column(String(64), nullable=True)

    # Attestation, captured at generation time.
    chain_head_seq = Column(Integer, nullable=True)
    chain_head_hash = Column(String(64), nullable=True)
    chain_verified = Column(Boolean, nullable=True)
    anchors_ok = Column(Boolean, nullable=True)

    counts = Column(JSONB, nullable=False, server_default="{}")

    # What this report was a report *of*: the roster filters for an estate
    # export, the device id for a single-device one. Stored because a
    # filtered document that states a count without stating the filter
    # cannot be read correctly a year later, and cannot be reproduced.
    params = Column(JSONB, nullable=False, server_default="{}")

from datetime import datetime, timezone

from sqlalchemy import (
    Column, DateTime, ForeignKey, Integer, String, Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.core.database import Base


class ComplianceRun(Base):
    """One evaluation of the whole check set.

    Runs are persisted rather than recomputed because a report has to show
    what was true when it was issued. Re-evaluating at read time would mean
    a report printed twice could disagree with itself, and that a finding
    could vanish from an issued document because somebody fixed it
    afterwards -- which is the opposite of evidence.
    """

    __tablename__ = "compliance_runs"

    id = Column(Integer, primary_key=True, index=True)
    started_at = Column(DateTime(timezone=True), nullable=False,
                        default=lambda: datetime.now(timezone.utc))
    finished_at = Column(DateTime(timezone=True), nullable=True)

    trigger = Column(String(16), nullable=False, default="manual")  # manual|scheduled|api
    actor_name = Column(String(100), nullable=False)

    # Hash of the check registry *and* the policy file. Two runs are only
    # comparable when they measured the same rules with the same thresholds;
    # without this, a tightened threshold looks like the estate degrading.
    checks_version = Column(String(16), nullable=False)

    devices_evaluated = Column(Integer, nullable=False, default=0)
    checks_evaluated = Column(Integer, nullable=False, default=0)

    count_pass = Column(Integer, nullable=False, default=0)
    count_fail = Column(Integer, nullable=False, default=0)
    count_warn = Column(Integer, nullable=False, default=0)
    count_error = Column(Integer, nullable=False, default=0)
    count_skip = Column(Integer, nullable=False, default=0)

    # Per-check outcome. The headline a person should read: "eight checks
    # failing" is actionable, where "1027 findings" rises with the size of
    # the estate and tells nobody what to do.
    checks_passing = Column(Integer, nullable=False, default=0)
    checks_warning = Column(Integer, nullable=False, default=0)
    checks_failing = Column(Integer, nullable=False, default=0)
    checks_waived = Column(Integer, nullable=False, default=0)
    count_waived = Column(Integer, nullable=False, default=0)

    # The audit chain head when the run finished, so a report drawn from this
    # run can state the trail state it was taken against.
    chain_head_seq = Column(Integer, nullable=True)
    chain_head_hash = Column(String(64), nullable=True)

    notes = Column(Text, nullable=True)


class ComplianceFinding(Base):
    """One check's verdict about one object, or about the estate as a whole.

    A check that passes still writes a row. "No findings" and "the check did
    not run" look identical in an empty table, and an auditor needs to tell
    them apart -- so a pass is recorded as positively as a failure.
    """

    __tablename__ = "compliance_findings"

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(Integer, ForeignKey("compliance_runs.id", ondelete="CASCADE"),
                    nullable=False, index=True)

    check_id = Column(String(32), nullable=False, index=True)
    title = Column(String(255), nullable=False)
    severity = Column(String(16), nullable=False)        # critical|high|medium|low|info
    status = Column(String(16), nullable=False)   # pass|fail|warn|error|skip|waived

    # Set when a waiver matched this finding at the moment the run was made.
    # Applied at write time and stored, never joined at read time: a waiver
    # created today must not silently rewrite what a report issued last
    # month said. RESTRICT rather than SET NULL for the same reason -- a
    # deleted waiver would quietly orphan the justification for a finding
    # that an issued report describes as accepted.
    waiver_id = Column(
        Integer, ForeignKey("compliance_waivers.id", ondelete="RESTRICT"),
        nullable=True, index=True,
    )

    object_type = Column(String(32), nullable=True)
    object_id = Column(String(64), nullable=True)
    object_label = Column(String(255), nullable=True)

    # What was measured, and the policy it was measured against, in words.
    observed = Column(JSONB, nullable=False, server_default="{}")
    expected = Column(String(500), nullable=True)
    message = Column(Text, nullable=True)

    # Control references, e.g. ['CIS 1.1', 'ISO A.8.9']. Optional by design:
    # the rule set is this product's own, and framework mapping is a label
    # on top of it rather than the thing that defines it.
    tags = Column(ARRAY(String(64)), nullable=False, server_default="{}")

    # The run in which this exact finding first appeared, carried forward
    # while it stays open. Turns "12 open findings" into "3 of them have
    # been open since March", which is the question that actually matters.
    first_seen_run_id = Column(Integer, nullable=True)


class ComplianceWaiver(Base):
    """An accepted risk, with a name against it and an end date.

    Without waivers, a finding nobody intends to fix stays red forever and
    people learn to ignore the colour -- which costs more than the finding
    did. With them, "accepted until June, by this person, for this reason"
    is a statement an auditor can evaluate.

    Revoked, never deleted. Who accepted which risk, and who later withdrew
    that acceptance, is itself audit material; a DELETE would destroy
    exactly the record an auditor asks for. There is no delete endpoint and
    the foreign key from findings is RESTRICT.
    """

    __tablename__ = "compliance_waivers"

    id = Column(Integer, primary_key=True, index=True)
    check_id = Column(String(32), nullable=False, index=True)

    # NULL object_id waives the check for every object. Narrow waivers are
    # the norm; a blanket one is close to disabling the check and the UI
    # says so.
    object_type = Column(String(32), nullable=True)
    object_id = Column(String(64), nullable=True)
    object_label = Column(String(255), nullable=True)

    reason = Column(Text, nullable=False)
    approved_by = Column(String(100), nullable=False)
    approved_at = Column(DateTime(timezone=True), nullable=False,
                         default=lambda: datetime.now(timezone.utc))
    # Nullable, but the API refuses to create one without it unless the
    # caller is explicit: an open-ended waiver is a permanent silent
    # exception, which is the thing waivers are supposed to prevent.
    expires_at = Column(DateTime(timezone=True), nullable=True)

    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_by = Column(String(100), nullable=True)
    revoke_reason = Column(Text, nullable=True)

    def is_active(self, at: datetime) -> bool:
        if self.revoked_at is not None:
            return False
        if self.expires_at is not None and self.expires_at <= at:
            return False
        return True

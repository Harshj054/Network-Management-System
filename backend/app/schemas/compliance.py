from datetime import datetime

from pydantic import BaseModel


class ComplianceRunOut(BaseModel):
    id: int
    started_at: datetime
    finished_at: datetime | None
    trigger: str
    actor_name: str
    checks_version: str
    devices_evaluated: int
    checks_evaluated: int
    checks_passing: int
    checks_warning: int
    checks_failing: int
    checks_waived: int
    count_pass: int
    count_fail: int
    count_warn: int
    count_error: int
    count_skip: int
    count_waived: int
    chain_head_seq: int | None
    chain_head_hash: str | None
    notes: str | None

    model_config = {"from_attributes": True}


class WaiverSummary(BaseModel):
    """The justification, attached to the finding it excuses.

    Carried on the finding so a report can print "accepted until June, by
    X, because Y" next to the thing being accepted, rather than making the
    reader cross-reference a separate waiver list.
    """

    id: int
    reason: str
    approved_by: str
    approved_at: datetime
    expires_at: datetime | None


class ComplianceFindingOut(BaseModel):
    id: int
    run_id: int
    check_id: str
    title: str
    severity: str
    status: str
    object_type: str | None
    object_id: str | None
    object_label: str | None
    observed: dict
    expected: str | None
    message: str | None
    tags: list[str]
    first_seen_run_id: int | None
    waiver_id: int | None = None
    waiver: WaiverSummary | None = None

    model_config = {"from_attributes": True}


class CheckOut(BaseModel):
    """A check as configured right now, not as it was in any past run."""

    id: str
    title: str
    severity: str
    scope: str
    expected: str
    rationale: str
    tags: list[str]
    enabled: bool


class CheckCatalogue(BaseModel):
    checks: list[CheckOut]
    checks_version: str
    policy_source: str
    settings: dict


class TrendPoint(BaseModel):
    run_id: int
    started_at: datetime
    checks_version: str
    checks_passing: int
    checks_warning: int
    checks_failing: int
    checks_waived: int
    count_fail: int
    count_warn: int
    # False when this run measured a different rule set from the newest one,
    # so a chart can break the line instead of implying a like-for-like move.
    comparable: bool


class WaiverCreate(BaseModel):
    check_id: str
    reason: str
    expires_at: datetime | None = None
    object_type: str | None = None
    object_id: str | None = None
    object_label: str | None = None
    # An open-ended waiver is a permanent silent exception, which is the
    # thing waivers exist to prevent. Allowed, but only when the caller says
    # so explicitly, and the UI makes it a deliberate second action.
    acknowledge_no_expiry: bool = False


class WaiverRevoke(BaseModel):
    reason: str


class WaiverOut(BaseModel):
    id: int
    check_id: str
    object_type: str | None
    object_id: str | None
    object_label: str | None
    reason: str
    approved_by: str
    approved_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    revoked_by: str | None
    revoke_reason: str | None
    # Derived for the UI; not stored, because "active" depends on the clock.
    active: bool
    expired: bool
    days_until_expiry: int | None

    model_config = {"from_attributes": True}

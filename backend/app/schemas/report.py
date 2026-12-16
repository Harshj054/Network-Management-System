from datetime import datetime

from pydantic import BaseModel, Field


class EstateFilters(BaseModel):
    """The roster filters an estate export was taken under.

    Stored with the report and printed in it. A filtered document that
    states "72 devices" without stating which 72 cannot be read correctly
    later, and cannot be reproduced.
    """

    q: str | None = Field(None, max_length=200)
    status: str | None = Field(None, max_length=20)
    snmp_status: str | None = Field(None, max_length=10)
    device_type: str | None = Field(None, max_length=32)
    vendor: str | None = Field(None, max_length=100)
    location: str | None = Field(None, max_length=255)
    missing: str | None = Field(None, max_length=32)
    with_alerts: bool | None = None
    group_id: int | None = None
    sort: str | None = Field(None, max_length=32)
    order: str | None = Field(None, pattern="^(asc|desc)$")


class ReportCreate(BaseModel):
    kind: str = Field(
        "combined", pattern="^(activity|compliance|combined|estate|device|daily_summary)$"
    )
    fmt: str = Field("pdf", pattern="^(pdf|csv|xlsx|xml)$")
    title: str | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None
    sections: list[str] | None = None
    # Pinned rather than "latest": a report must describe the run it was
    # drawn from, not whichever run happens to be newest when it is read.
    compliance_run_id: int | None = None

    # kind="device": which device. kind="estate": which subset.
    device_id: int | None = None
    filters: EstateFilters | None = None


class ReportOut(BaseModel):
    id: int
    reference: str
    created_at: datetime
    completed_at: datetime | None
    requested_by: str
    kind: str
    fmt: str
    title: str
    period_start: datetime | None
    period_end: datetime | None
    sections: list[str]
    compliance_run_id: int | None
    status: str
    error: str | None
    file_bytes: int | None
    file_sha256: str | None
    chain_head_seq: int | None
    chain_head_hash: str | None
    chain_verified: bool | None
    anchors_ok: bool | None
    counts: dict
    params: dict = {}


class ReportVerify(BaseModel):
    report_id: int
    ok: bool
    reason: str | None = None
    sha256: str | None = None
    recorded_sha256: str | None = None
    actual_sha256: str | None = None
    bytes: int | None = None
    # Restated on every verification, because "the checksum matches" is a
    # narrower claim than people read it as.
    proves: str
    does_not_prove: str

"""SLA targets (Task 3.2) and link groups (Task 3.3)."""
from datetime import datetime, time

from pydantic import BaseModel, Field, field_validator, model_validator

from app.alarms.catalog import CATALOG


class TargetIn(BaseModel):
    metric_name: str
    comparator: str = Field("<=", pattern="^(<=|>=)$")
    target_value: float
    required_pct: float = Field(95.0, gt=0, le=100)

    @field_validator("metric_name")
    @classmethod
    def _metric(cls, v):
        if v not in CATALOG:
            raise ValueError(f"{v!r} has no SLA measurement")
        return v


class TargetOut(TargetIn):
    id: int
    model_config = {"from_attributes": True}


class SlaIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    enabled: bool = True
    scope_type: str = Field(..., pattern="^(all|critical|group|branch|device)$")
    scope_id: int | None = None
    period: str = Field("month", pattern="^(week|month|quarter)$")
    calendar: str = Field("24x7", pattern="^(24x7|business)$")
    business_days: list[int] = [0, 1, 2, 3, 4]
    business_start: time = time(9, 0)
    business_end: time = time(18, 0)
    availability_target_pct: float | None = Field(None, gt=0, le=100)
    warning_budget_pct: int = Field(80, ge=1, le=100)
    alarms_enabled: bool = True
    breach_severity: str = Field("major", pattern="^(critical|major|minor|warning)$")
    targets: list[TargetIn] = Field(default_factory=list, max_length=10)

    @field_validator("business_days")
    @classmethod
    def _days(cls, v):
        if not v or any(d < 0 or d > 6 for d in v):
            raise ValueError("Business days are 0 (Monday) to 6 (Sunday); choose at least one")
        return sorted(set(v))

    @model_validator(mode="after")
    def _shape(self):
        if self.scope_type in ("all", "critical"):
            self.scope_id = None
        elif self.scope_id is None:
            raise ValueError(f"Choose the {self.scope_type}")
        if self.business_end <= self.business_start:
            raise ValueError("Business hours must end after they start")
        if self.availability_target_pct is None and not self.targets:
            raise ValueError("Set an availability target or at least one performance target")
        metrics = [t.metric_name for t in self.targets]
        if len(metrics) != len(set(metrics)):
            raise ValueError("One target per metric")
        return self


class StandingOut(BaseModel):
    device_id: int | None
    device_label: str | None = None
    ip_address: str | None = None
    target: str
    target_label: str = ""
    period_start: datetime
    period_end: datetime
    target_pct: float
    compliance_pct: float | None
    measured_seconds: float
    bad_seconds: float
    excluded_seconds: float
    budget_seconds: float
    budget_remaining_seconds: float
    budget_used_pct: float | None
    state: str
    detail: dict | None = None
    evaluated_at: datetime
    model_config = {"from_attributes": True}


class SlaOut(BaseModel):
    id: int
    name: str
    description: str | None
    enabled: bool
    scope_type: str
    scope_id: int | None
    scope_label: str = ""
    period: str
    calendar: str
    business_days: list[int]
    business_start: time
    business_end: time
    availability_target_pct: float | None
    warning_budget_pct: int
    alarms_enabled: bool
    breach_severity: str
    targets: list[TargetOut]
    created_at: datetime
    updated_at: datetime
    summary: list[StandingOut] = []
    model_config = {"from_attributes": True}


# ── Link groups (Task 3.3) ─────────────────────────────────────────────────

class MemberIn(BaseModel):
    device_id: int
    interface: str = Field(..., min_length=1, max_length=255)
    role: str = Field("primary", pattern="^(primary|secondary|backup)$")
    isp_name: str | None = Field(None, max_length=120)
    circuit_id: str | None = Field(None, max_length=120)
    target_pct: float | None = Field(None, gt=0, le=100)


class MemberOut(MemberIn):
    id: int
    position: int
    device_label: str | None = None
    ip_address: str | None = None
    current_state: str | None = None
    state_since: datetime | None = None
    model_config = {"from_attributes": True}


class LinkGroupIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    site: str | None = Field(None, max_length=120)
    description: str | None = Field(None, max_length=2000)
    enabled: bool = True
    period: str = Field("month", pattern="^(week|month|quarter)$")
    combined_target_pct: float | None = Field(None, gt=0, le=100)
    alarm_all_down: bool = True
    down_severity: str = Field("critical", pattern="^(critical|major|minor|warning)$")
    members: list[MemberIn] = Field(..., min_length=2, max_length=8)

    @model_validator(mode="after")
    def _members(self):
        keys = [(m.device_id, m.interface) for m in self.members]
        if len(keys) != len(set(keys)):
            raise ValueError("Each interface can be a member once")
        if not any(m.role == "primary" for m in self.members):
            raise ValueError("Mark one link as primary")
        return self


class LinkGroupOut(BaseModel):
    id: int
    name: str
    site: str | None
    description: str | None
    enabled: bool
    period: str
    combined_target_pct: float | None
    alarm_all_down: bool
    down_severity: str
    members: list[MemberOut]
    created_at: datetime
    updated_at: datetime
    current_state: str | None = None       # up | degraded | down | unknown
    period_figures: dict | None = None
    model_config = {"from_attributes": True}

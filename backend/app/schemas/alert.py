from datetime import datetime

from pydantic import BaseModel, Field, field_validator, model_validator

from app.alarms.contract import SEVERITY_VALUES, SOURCES, Severity


class AlertRuleCreate(BaseModel):
    metric_name: str
    operator: str
    threshold: float
    severity: str = "warning"

    @field_validator("severity")
    @classmethod
    def _sev(cls, v):
        return Severity.parse(v).value


class AlertRuleUpdate(BaseModel):
    metric_name: str | None = None
    operator: str | None = None
    threshold: float | None = None
    severity: str | None = None

    @field_validator("severity")
    @classmethod
    def _sev(cls, v):
        return None if v is None else Severity.parse(v).value


class AlertRuleOut(BaseModel):
    id: int
    metric_name: str
    operator: str
    threshold: float
    severity: str

    model_config = {"from_attributes": True}


class ActiveAlertOut(BaseModel):
    id: int
    device_id: int | None = None
    alert_rule_id: int | None = None
    message: str
    severity: str
    triggered_at: datetime
    resolved_at: datetime | None = None
    # K1
    source: str = "rule"
    dedup_key: str | None = None
    labels: dict = {}
    metric_name: str | None = None
    value: float | None = None
    # Pipeline
    state: str = "active"
    count: int = 1
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None
    parent_alert_id: int | None = None
    suppressed_by: str | None = None
    cleared_reason: str | None = None
    clear_message: str | None = None
    acknowledged_at: datetime | None = None
    acknowledged_by: int | None = None
    # Event category (4.3) and workflow (4.4)
    category: str | None = None
    impact: str | None = None
    assignee_team_id: int | None = None
    assignee_user_id: int | None = None
    assigned_at: datetime | None = None
    response_due_at: datetime | None = None
    due_at: datetime | None = None
    overdue_at: datetime | None = None
    lifecycle: str = "new"
    # Filled by the list routes.
    device_label: str | None = None
    ip_address: str | None = None
    acknowledged_by_name: str | None = None
    suppressed_reason: str | None = None
    children_count: int = 0
    assignee_name: str | None = None
    team_name: str | None = None
    response_overdue: bool = False

    model_config = {"from_attributes": True}


class AlertDetailOut(ActiveAlertOut):
    children: list[ActiveAlertOut] = []
    parent: ActiveAlertOut | None = None


class AlertCountsOut(BaseModel):
    active: int
    suppressed: int
    acknowledged: int
    by_severity: dict[str, int]


class SuppressionRuleIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    enabled: bool = True
    scope_type: str = Field("all", pattern="^(all|group|branch|device)$")
    scope_id: int | None = None
    severities: list[str] | None = None
    sources: list[str] | None = None
    metric_names: list[str] | None = None
    message_regex: str | None = Field(None, max_length=200)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    action: str = Field("suppress", pattern="^(suppress|drop)$")
    comment: str | None = Field(None, max_length=2000)

    @field_validator("severities")
    @classmethod
    def _sevs(cls, v):
        if not v:
            return None
        out = []
        for s in v:
            sev = Severity.parse(s)
            if not sev.is_alarm:
                raise ValueError("Info is not an alarm severity")
            out.append(sev.value)
        return sorted(set(out))

    @field_validator("sources")
    @classmethod
    def _sources(cls, v):
        if not v:
            return None
        bad = [s for s in v if s not in SOURCES]
        if bad:
            raise ValueError(f"Unknown source {bad[0]!r}")
        return sorted(set(v))

    @field_validator("metric_names")
    @classmethod
    def _metrics(cls, v):
        return sorted({m.strip() for m in v if m.strip()}) or None if v else None

    @field_validator("message_regex")
    @classmethod
    def _regex(cls, v):
        from app.alarms.suppression import compile_pattern
        if v is None or not v.strip():
            return None
        compile_pattern(v)   # ValueError -> 422
        return v

    @model_validator(mode="after")
    def _scope(self):
        if self.scope_type == "all":
            self.scope_id = None
        elif self.scope_id is None:
            raise ValueError(f"Choose the {self.scope_type} this rule applies to")
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValueError("The end must be after the start")
        return self


class SuppressionRuleOut(SuppressionRuleIn):
    id: int
    created_by: int | None = None
    created_at: datetime
    updated_at: datetime
    scope_label: str | None = None
    in_force: bool = True
    dropped: int = 0

    model_config = {"from_attributes": True}

    # Stored rows are trusted; don't recompile on the way out.
    @field_validator("message_regex")
    @classmethod
    def _regex(cls, v):
        return v


class SuppressionRuleTestIn(SuppressionRuleIn):
    name: str = "test"
    days: int = Field(7, ge=1, le=31)


class HoldIn(BaseModel):
    raise_: int = Field(0, ge=0, le=3600, alias="raise")
    clear: int = Field(0, ge=0, le=3600)

    model_config = {"populate_by_name": True}


class AlarmSettingsIn(BaseModel):
    hold_raise_seconds_default: int = Field(0, ge=0, le=3600)
    hold_clear_seconds_default: int = Field(0, ge=0, le=3600)
    hold_overrides: dict[str, HoldIn] = {}
    flood_device_limit: int = Field(20, ge=1, le=10000)
    flood_device_window_s: int = Field(60, ge=5, le=3600)
    flood_global_limit: int = Field(200, ge=1, le=100000)
    flood_global_window_s: int = Field(60, ge=5, le=3600)
    flood_quiet_s: int = Field(120, ge=10, le=3600)
    correlation_enabled: bool = True
    correlation_grace_s: int = Field(120, ge=0, le=3600)

    @field_validator("hold_overrides")
    @classmethod
    def _sources(cls, v):
        bad = [k for k in v if k not in SOURCES]
        if bad:
            raise ValueError(f"Unknown source {bad[0]!r}")
        return v


class AlarmSettingsOut(BaseModel):
    hold_raise_seconds_default: int
    hold_clear_seconds_default: int
    hold_overrides: dict
    flood_device_limit: int
    flood_device_window_s: int
    flood_global_limit: int
    flood_global_window_s: int
    flood_quiet_s: int
    correlation_enabled: bool
    correlation_grace_s: int
    updated_at: datetime | None = None
    updated_by: int | None = None
    # Sources whose hold is fixed at 0 (one-shot, decision 17).
    no_hold_sources: list[str] = ["syslog", "trap", "flood"]

    model_config = {"from_attributes": True}


class SyslogOut(BaseModel):
    timestamp: datetime
    device_id: int
    facility: int | None = None
    severity: str
    message: str
    # Task 5.2
    app_name: str | None = None
    msgid: str | None = None
    facility_name: str | None = None
    hostname: str | None = None
    ip_address: str | None = None
    os_type: str | None = None

    model_config = {"from_attributes": True}


__all__ = ["SEVERITY_VALUES"]

"""Maintenance windows (Task 3.1)."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

from app.maintenance.service import COMPONENTS

IST = ZoneInfo("Asia/Kolkata")


class WindowIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    reason: str | None = Field(None, max_length=500)
    enabled: bool = True
    scope_type: str = Field(..., pattern="^(device|group|branch|all)$")
    scope_ids: list[int] | None = Field(None, max_length=5000)
    components: list[str] | None = None
    suppress_polling: bool = True
    suppress_alarms: bool = True
    pause_sla: bool = True
    # A naive time is read as IST, like every other time typed into the UI.
    starts_at: datetime
    duration_minutes: int = Field(..., ge=1, le=10080)
    recurrence: str = Field("none", pattern="^(none|daily|weekly|monthly)$")
    interval: int = Field(1, ge=1, le=52)
    weekdays: list[int] | None = None
    month_day: int | None = None
    until_date: date | None = None
    occurrence_count: int | None = Field(None, ge=1, le=1000)
    timezone: str = "Asia/Kolkata"

    @field_validator("starts_at")
    @classmethod
    def _aware(cls, v: datetime):
        return v.replace(tzinfo=IST) if v.tzinfo is None else v

    @field_validator("components")
    @classmethod
    def _components(cls, v):
        if not v:
            return None
        bad = [c for c in v if c not in COMPONENTS]
        if bad:
            raise ValueError(f"Unknown component(s): {', '.join(bad)}")
        return sorted(set(v))

    @field_validator("weekdays")
    @classmethod
    def _weekdays(cls, v):
        if not v:
            return None
        if any(d < 0 or d > 6 for d in v):
            raise ValueError("Weekdays are 0 (Monday) to 6 (Sunday)")
        return sorted(set(v))

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v):
        try:
            ZoneInfo(v)
        except Exception:
            raise ValueError(f"Unknown time zone {v!r}")
        return v

    @model_validator(mode="after")
    def _shape(self):
        if self.scope_type == "all":
            if self.scope_ids:
                raise ValueError("A window for every device takes no scope ids")
            self.scope_ids = None
        else:
            ids = sorted(set(self.scope_ids or []))
            if not ids:
                raise ValueError(f"Choose at least one {self.scope_type}")
            self.scope_ids = ids
        if not (self.suppress_polling or self.suppress_alarms or self.pause_sla):
            raise ValueError("A window must stop polling, hide alarms or pause the SLA clock")
        if self.recurrence != "weekly":
            self.weekdays = None
        if self.recurrence != "monthly":
            self.month_day = None
        elif self.month_day is not None and not (self.month_day == -1 or 1 <= self.month_day <= 31):
            raise ValueError("Day of month is 1–31, or -1 for the last day")
        if self.recurrence == "none":
            self.until_date = self.occurrence_count = None
            self.interval = 1
        elif self.until_date is not None and self.occurrence_count is not None:
            raise ValueError("End a series on a date or after a number of times, not both")
        if self.until_date is not None and self.until_date < self.starts_at.astimezone(
                ZoneInfo(self.timezone)).date():
            raise ValueError("The series ends before it starts")
        return self


class OccurrenceOut(BaseModel):
    id: int
    window_id: int | None
    name: str
    starts_at: datetime
    ends_at: datetime
    scope_type: str
    scope_ids: list[int] | None
    components: list[str] | None
    suppress_polling: bool
    suppress_alarms: bool
    pause_sla: bool
    ended_early_at: datetime | None = None
    model_config = {"from_attributes": True}


class WindowOut(BaseModel):
    id: int
    name: str
    description: str | None
    reason: str | None
    enabled: bool
    scope_type: str
    scope_ids: list[int] | None
    components: list[str] | None
    suppress_polling: bool
    suppress_alarms: bool
    pause_sla: bool
    starts_at: datetime
    duration_minutes: int
    recurrence: str
    interval: int
    weekdays: list[int] | None
    month_day: int | None
    until_date: date | None
    occurrence_count: int | None
    timezone: str
    created_by: int | None
    created_at: datetime
    updated_at: datetime
    # Derived
    schedule_text: str = ""
    state: str = "upcoming"            # active | upcoming | ended | disabled
    current: OccurrenceOut | None = None
    next: OccurrenceOut | None = None
    scope_labels: list[str] = []
    device_count: int = 0
    created_by_name: str | None = None
    model_config = {"from_attributes": True}


class PreviewOut(BaseModel):
    schedule_text: str
    occurrences: list[dict]

"""Notification channels, policies, log, inbox and preferences (Task 5.1)."""
from datetime import datetime

from pydantic import BaseModel, Field, field_validator, model_validator

from app.notify import render as R

_SCOPE = "^(all|critical|group|branch|device)$"
_SEV = {"critical", "major", "minor", "warning"}
_EVENTS = {"raised", "acknowledged", "assigned", "response_overdue", "overdue", "cleared"}


class ChannelIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    kind: str = Field(..., pattern="^(popup|audio|script|snmp_trap|webhook|email|sms)$")
    enabled: bool = True
    config: dict = Field(default_factory=dict)
    # Write-only. None keeps the stored value; "" clears it.
    secret: str | None = Field(None, max_length=2000)


class ChannelOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    kind: str
    enabled: bool
    config: dict
    has_secret: bool = False
    used_by: list[str] = []
    model_config = {"from_attributes": True}


class StepIn(BaseModel):
    delay_minutes: int = Field(0, ge=0, le=10080)
    channel_ids: list[int] = Field(..., min_length=1, max_length=20)
    user_ids: list[int] = Field(default_factory=list, max_length=200)
    team_ids: list[int] = Field(default_factory=list, max_length=50)
    until: str = Field("acknowledged", pattern="^(acknowledged|cleared)$")


class WindowIn(BaseModel):
    days: list[int] = Field(default_factory=lambda: list(range(7)))
    start: str = "00:00"
    end: str = "24:00"


class PolicyIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    enabled: bool = True
    priority: int = Field(100, ge=0, le=100000)
    stop_on_match: bool = False
    scope_type: str = Field("all", pattern=_SCOPE)
    scope_id: int | None = None
    severities: list[str] | None = None
    sources: list[str] | None = None
    categories: list[str] | None = None
    on_events: list[str] = Field(default_factory=lambda: ["raised"], min_length=1)
    schedule: list[WindowIn] = Field(default_factory=list, max_length=20)
    user_ids: list[int] = Field(default_factory=list, max_length=200)
    team_ids: list[int] = Field(default_factory=list, max_length=50)
    notify_assignee: bool = False
    steps: list[StepIn] = Field(..., min_length=1, max_length=10)
    throttle_minutes: int = Field(0, ge=0, le=10080)
    max_per_hour: int | None = Field(None, ge=1, le=100000)

    @model_validator(mode="after")
    def _shape(self):
        if self.scope_type in ("all", "critical"):
            self.scope_id = None
        elif self.scope_id is None:
            raise ValueError(f"Choose the {self.scope_type}")
        if self.severities is not None:
            bad = set(self.severities) - _SEV
            if bad:
                raise ValueError(f"Unknown severities: {', '.join(sorted(bad))}")
            self.severities = self.severities or None
        self.sources = self.sources or None
        self.categories = self.categories or None
        bad = set(self.on_events) - _EVENTS
        if bad:
            raise ValueError(f"Unknown events: {', '.join(sorted(bad))}")
        if self.steps[0].delay_minutes != 0:
            raise ValueError("The first step goes immediately (delay 0)")
        delays = [s.delay_minutes for s in self.steps]
        if delays != sorted(delays) or len(set(delays)) != len(delays):
            raise ValueError("Escalation delays must increase step by step")
        return self

    @field_validator("schedule")
    @classmethod
    def _schedule(cls, v):
        try:
            R.validate_schedule([w.model_dump() for w in v])
        except ValueError as e:
            raise ValueError(str(e))
        return v


class PolicyOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    enabled: bool
    priority: int
    stop_on_match: bool
    scope_type: str
    scope_id: int | None = None
    scope_label: str | None = None
    severities: list[str] | None = None
    sources: list[str] | None = None
    categories: list[str] | None = None
    on_events: list[str]
    schedule: list[dict]
    user_ids: list[int]
    team_ids: list[int]
    notify_assignee: bool
    steps: list[dict]
    throttle_minutes: int
    max_per_hour: int | None = None
    active_now: bool = False
    model_config = {"from_attributes": True}


class LogOut(BaseModel):
    id: int
    at: datetime
    policy_id: int | None = None
    policy_name: str | None = None
    channel_id: int | None = None
    channel_name: str | None = None
    alert_id: int | None = None
    device_id: int | None = None
    event: str
    step: int
    kind: str
    status: str
    attempts: int
    recipients: list[int] = []
    error: str | None = None
    result: dict | None = None
    model_config = {"from_attributes": True}


class InboxOut(BaseModel):
    id: int
    alert_id: int | None = None
    kind: str
    severity: str
    title: str
    message: str
    sound: str | None = None
    created_at: datetime
    model_config = {"from_attributes": True}


class AckIn(BaseModel):
    ids: list[int] | None = Field(None, max_length=1000)


class AudioPref(BaseModel):
    enabled: bool = True
    sound: str = Field("beep", pattern="^(siren|alarm|beep|chime|bell)$")
    volume: float = Field(0.7, ge=0, le=1)


class PrefsIn(BaseModel):
    muted: bool = False
    audio: dict[str, AudioPref] = Field(default_factory=dict)

    @field_validator("audio")
    @classmethod
    def _sev(cls, v):
        bad = set(v) - _SEV
        if bad:
            raise ValueError(f"Unknown severities: {', '.join(sorted(bad))}")
        return v


class PrefsOut(PrefsIn):
    pass

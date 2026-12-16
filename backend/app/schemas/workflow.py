"""Alarm workflow (Task 4.4)."""
from datetime import datetime

from pydantic import BaseModel, Field, model_validator

_SCOPE = "^(all|critical|group|branch|device)$"
_SEV = {"critical", "major", "minor", "warning"}


class TeamMemberIn(BaseModel):
    user_id: int
    role: str = Field("member", pattern="^(member|lead)$")


class TeamIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    enabled: bool = True
    members: list[TeamMemberIn] = Field(default_factory=list, max_length=500)


class TeamMemberOut(TeamMemberIn):
    id: int
    username: str | None = None
    model_config = {"from_attributes": True}


class TeamOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    enabled: bool
    members: list[TeamMemberOut] = []
    open_alarms: int = 0
    model_config = {"from_attributes": True}


class _Scoped(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    enabled: bool = True
    scope_type: str = Field("all", pattern=_SCOPE)
    scope_id: int | None = None
    severities: list[str] | None = None
    sources: list[str] | None = None
    team_id: int | None = None
    user_id: int | None = None

    @model_validator(mode="after")
    def _shape(self):
        if self.scope_type in ("all", "critical"):
            self.scope_id = None
        elif self.scope_id is None:
            raise ValueError(f"Choose the {self.scope_type}")
        if self.team_id is None and self.user_id is None:
            raise ValueError("Choose a team or a person")
        if self.severities is not None:
            bad = set(self.severities) - _SEV
            if bad:
                raise ValueError(f"Unknown severities: {', '.join(sorted(bad))}")
            self.severities = self.severities or None
        if self.sources is not None:
            from app.alarms.contract import SOURCES
            bad = set(self.sources) - set(SOURCES)
            if bad:
                raise ValueError(f"Unknown sources: {', '.join(sorted(bad))}")
            self.sources = self.sources or None
        return self


class AssignmentRuleIn(_Scoped):
    priority: int = Field(100, ge=0, le=100000)
    categories: list[str] | None = None
    set_impact: str | None = Field(None, pattern="^(high|medium|low)$")


class AssignmentRuleOut(AssignmentRuleIn):
    id: int
    scope_label: str | None = None
    team_name: str | None = None
    user_name: str | None = None
    model_config = {"from_attributes": True}


class StakeholderRuleIn(_Scoped):
    on_events: list[str] = Field(default_factory=lambda: ["raised"], min_length=1)

    @model_validator(mode="after")
    def _events(self):
        bad = set(self.on_events) - {"raised", "assigned", "overdue", "resolved"}
        if bad:
            raise ValueError(f"Unknown events: {', '.join(sorted(bad))}")
        return self


class StakeholderRuleOut(StakeholderRuleIn):
    id: int
    scope_label: str | None = None
    team_name: str | None = None
    user_name: str | None = None
    model_config = {"from_attributes": True}


class DeadlinePolicyIn(BaseModel):
    severity: str = Field(..., pattern="^(critical|major|minor|warning)$")
    impact: str = Field(..., pattern="^(high|medium|low)$")
    response_minutes: int = Field(..., gt=0, le=525600)
    resolution_minutes: int = Field(..., gt=0, le=525600)

    @model_validator(mode="after")
    def _order(self):
        if self.resolution_minutes < self.response_minutes:
            raise ValueError("Resolution time must be at least the response time")
        return self


class DeadlinePolicyOut(DeadlinePolicyIn):
    id: int
    model_config = {"from_attributes": True}


class AssignIn(BaseModel):
    team_id: int | None = None
    user_id: int | None = None
    note: str | None = Field(None, max_length=4000)


class NoteIn(BaseModel):
    note: str = Field(..., min_length=1, max_length=4000)


class ImpactIn(BaseModel):
    impact: str = Field(..., pattern="^(high|medium|low)$")
    recompute_deadlines: bool = True


class ActivityOut(BaseModel):
    id: int
    alert_id: int
    at: datetime
    actor: str
    actor_user_id: int | None = None
    kind: str
    note: str | None = None
    detail: dict = {}
    model_config = {"from_attributes": True}

from datetime import datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_validator

from app.collection.contract import (
    AVAILABILITY, COMPONENTS, TARGETED_COMPONENTS,
)
from app.collection.limits import all_limits, limits_for

ScopeType = Literal["global", "group", "branch", "critical", "device"]
Component = Literal["all", "availability", "system", "interfaces", "storage",
                    "processes", "vendor", "inventory"]

# Bounds for a value that may apply to any component (a profile window, or
# a policy on "all"): the loosest floor and the loosest ceiling. The
# resolver still clamps per component, and the effective view shows it.
ANY_MIN = min(l.minimum for l in all_limits().values())
ANY_MAX = max(l.maximum for l in all_limits().values())


def _check_interval(value: int | None, component: str) -> int | None:
    if value is None:
        return None
    if component == "all":
        lo, hi = ANY_MIN, ANY_MAX
    else:
        lim = limits_for(component)
        lo, hi = lim.minimum, lim.maximum
    if not lo <= value <= hi:
        raise ValueError(f"Interval for {component} must be between {lo} and {hi} seconds")
    return value


# ── Profiles ────────────────────────────────────────────────────────────────

class WindowIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    days: int = Field(..., ge=1, le=127, description="Bitmask, Monday = 1 ... Sunday = 64")
    start_local: time
    end_local: time
    interval_seconds: int | None = Field(None, description="Null: do not poll in this window")

    @field_validator("interval_seconds")
    @classmethod
    def _interval(cls, v):
        return _check_interval(v, "all")


class WindowOut(WindowIn):
    id: int
    position: int
    model_config = {"from_attributes": True}


class ProfileIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str | None = Field(None, max_length=2000)
    timezone: str = "Asia/Kolkata"
    default_interval_seconds: int | None = Field(
        None, description="Interval outside every window. Null: do not poll then.")
    windows: list[WindowIn] = Field(default_factory=list, max_length=50)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v):
        try:
            ZoneInfo(v)
        except Exception:
            raise ValueError(f"Unknown timezone “{v}”") from None
        return v

    @field_validator("default_interval_seconds")
    @classmethod
    def _default(cls, v):
        return _check_interval(v, "all")


class ProfileOut(BaseModel):
    id: int
    name: str
    description: str | None
    timezone: str
    default_interval_seconds: int | None
    windows: list[WindowOut]
    created_at: datetime
    updated_at: datetime
    used_by: int = 0
    # What the profile says right now, for the editor's preview line.
    now_interval: int | None = None
    now_window: str | None = None
    next_change: datetime | None = None
    model_config = {"from_attributes": True}


# ── Policies ────────────────────────────────────────────────────────────────

class PolicyIn(BaseModel):
    scope_type: ScopeType
    scope_id: int | None = None
    component: Component
    target: str | None = Field(None, min_length=1, max_length=255)
    interval_seconds: int | None = None
    profile_id: int | None = None
    enabled: bool = True

    @model_validator(mode="after")
    def _consistent(self):
        if self.scope_type in ("global", "critical"):
            if self.scope_id is not None:
                raise ValueError(f"A {self.scope_type} policy has no scope_id")
        elif self.scope_id is None:
            raise ValueError(f"A {self.scope_type} policy needs a scope_id")
        if self.target is not None and not (
                self.scope_type == "device" and self.component in TARGETED_COMPONENTS):
            raise ValueError("Only a device's interfaces or storage can name a target")
        if self.enabled:
            if (self.interval_seconds is None) == (self.profile_id is None):
                raise ValueError("Give either interval_seconds or profile_id")
            _check_interval(self.interval_seconds, self.component)
        else:
            if self.component == AVAILABILITY:
                raise ValueError(
                    "Availability cannot be switched off; use a maintenance window instead")
            self.interval_seconds = None
            self.profile_id = None
        return self


class PolicyOut(BaseModel):
    id: int
    scope_type: str
    scope_id: int | None
    component: str
    target: str | None
    interval_seconds: int | None
    profile_id: int | None
    enabled: bool
    created_at: datetime
    updated_at: datetime
    model_config = {"from_attributes": True}


class BulkPolicyIn(BaseModel):
    """One setting applied to many devices, or to many interfaces of one."""
    device_ids: list[int] = Field(default_factory=list, max_length=5000)
    targets: list[str] = Field(default_factory=list, max_length=1000)
    component: Component
    interval_seconds: int | None = None
    profile_id: int | None = None
    enabled: bool = True
    # True: remove the overrides instead (back to inherited).
    reset: bool = False

    @model_validator(mode="after")
    def _consistent(self):
        if not self.device_ids:
            raise ValueError("Choose at least one device")
        if self.targets and (len(self.device_ids) != 1 or self.component not in TARGETED_COMPONENTS):
            raise ValueError("Targets apply to the interfaces or storage of a single device")
        if not self.reset:
            PolicyIn(scope_type="device", scope_id=self.device_ids[0], component=self.component,
                     target=self.targets[0] if self.targets else None,
                     interval_seconds=self.interval_seconds, profile_id=self.profile_id,
                     enabled=self.enabled)
        return self


# ── Effective schedule and live status ─────────────────────────────────────

class SourceOut(BaseModel):
    scope_type: str
    scope_id: int | None = None
    label: str
    policy_id: int | None = None


class EffectiveOut(BaseModel):
    component: str
    target: str | None = None
    interval: int | None
    polled: bool
    source: SourceOut
    profile_id: int | None = None
    profile_name: str | None = None
    window: str | None = None
    next_change: datetime | None = None
    own_policy_id: int | None = None   # a policy on exactly this object


class LimitsOut(BaseModel):
    component: str
    default: int
    minimum: int
    maximum: int


COMPONENT_KEYS = COMPONENTS

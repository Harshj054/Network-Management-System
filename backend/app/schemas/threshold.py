from datetime import datetime

from pydantic import BaseModel, Field, field_validator, model_validator

from app.alarms.catalog import CATALOG
from app.alarms.thresholds import Level, validate_levels


class LevelIn(BaseModel):
    severity: str = Field(..., pattern="^(critical|major|minor|warning)$")
    set_value: float
    reset_value: float


class LevelOut(LevelIn):
    id: int
    model_config = {"from_attributes": True}


class ProfileIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str | None = Field(None, max_length=2000)
    metric_name: str
    polarity: str = Field("rising", pattern="^(rising|falling)$")
    set_message: str | None = Field(None, max_length=500)
    reset_message: str | None = Field(None, max_length=500)
    enabled: bool = True
    levels: list[LevelIn] = Field(..., min_length=1, max_length=4)

    @field_validator("metric_name")
    @classmethod
    def _metric(cls, v):
        if v not in CATALOG:
            raise ValueError(f"{v!r} cannot carry a threshold")
        return v

    @field_validator("set_message", "reset_message")
    @classmethod
    def _blank(cls, v):
        return v.strip() or None if v else None

    @model_validator(mode="after")
    def _levels(self):
        errors = validate_levels(self.polarity, [
            Level(l.severity, l.set_value, l.reset_value) for l in self.levels])
        if errors:
            raise ValueError("; ".join(errors))
        return self


class ProfileOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    metric_name: str
    polarity: str
    set_message: str | None = None
    reset_message: str | None = None
    enabled: bool
    levels: list[LevelOut] = []
    created_at: datetime
    updated_at: datetime
    used_by: int = 0
    unit: str | None = None

    model_config = {"from_attributes": True}


class BindingIn(BaseModel):
    scope_type: str = Field(..., pattern="^(global|critical|group|branch|device)$")
    scope_id: int | None = None
    target: str | None = Field(None, max_length=255)
    metric_name: str
    mode: str = Field("apply", pattern="^(apply|disable)$")
    profile_id: int | None = None

    @field_validator("target")
    @classmethod
    def _target(cls, v):
        return v.strip() or None if v else None

    @model_validator(mode="after")
    def _check(self):
        if self.metric_name not in CATALOG:
            raise ValueError(f"{self.metric_name!r} cannot carry a threshold")
        if self.scope_type in ("global", "critical"):
            self.scope_id = None
        elif self.scope_id is None:
            raise ValueError(f"scope_id is required for {self.scope_type}")
        if self.target is not None:
            if self.scope_type != "device":
                raise ValueError("Only a device binding can name an interface or mount")
            if CATALOG[self.metric_name].label_kind not in ("interface", "mount"):
                raise ValueError(f"{CATALOG[self.metric_name].label} is not per interface or mount")
        if self.mode == "apply" and self.profile_id is None:
            raise ValueError("Choose a profile, or use Don't alarm")
        if self.mode == "disable":
            self.profile_id = None
        return self


class BindingOut(BindingIn):
    id: int
    created_by: int | None = None
    created_at: datetime
    updated_at: datetime
    profile_name: str | None = None
    scope_label: str | None = None

    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def _check(self):
        return self


class BulkBindingIn(BaseModel):
    device_ids: list[int] = Field(..., min_length=1, max_length=1000)
    targets: list[str] | None = Field(None, max_length=1000)
    metric_name: str
    profile_id: int | None = None
    mode: str = Field("apply", pattern="^(apply|disable)$")
    # Remove the device (or target) bindings instead: back to inherited.
    reset: bool = False

    @model_validator(mode="after")
    def _check(self):
        if self.metric_name not in CATALOG:
            raise ValueError(f"{self.metric_name!r} cannot carry a threshold")
        if self.targets and CATALOG[self.metric_name].label_kind not in ("interface", "mount"):
            raise ValueError(f"{CATALOG[self.metric_name].label} is not per interface or mount")
        if not self.reset and self.mode == "apply" and self.profile_id is None:
            raise ValueError("Choose a profile, or use Don't alarm")
        return self


class PreviewIn(BaseModel):
    device_id: int
    profile_id: int | None = None
    # An unsaved profile, from the editor.
    profile: ProfileIn | None = None
    target: str | None = None
    hours: int = Field(24, ge=1, le=168)

    @model_validator(mode="after")
    def _one(self):
        if (self.profile_id is None) == (self.profile is None):
            raise ValueError("Give profile_id or profile")
        return self

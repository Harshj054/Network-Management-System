"""Rule engine (Task 4.1)."""
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.rules import condition as C


class RuleIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    enabled: bool = True
    scope_type: str = Field("all", pattern="^(all|critical|group|branch|device|link_group)$")
    scope_id: int | None = None
    device_filter: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    condition: dict[str, Any]
    repeat_n: int = Field(1, ge=1, le=60)
    repeat_m: int = Field(1, ge=1, le=60)
    severity: str = Field("warning", pattern="^(error|warning|info)$")
    raise_message: str | None = Field(None, max_length=500)
    clear_message: str | None = Field(None, max_length=500)
    evaluate_every_s: int = Field(60, ge=30, le=86400)

    @field_validator("condition")
    @classmethod
    def _cond(cls, v):
        try:
            return C.validate(v)
        except C.ConditionError as e:
            raise ValueError(str(e))

    @field_validator("device_filter")
    @classmethod
    def _filters(cls, v):
        try:
            return C.validate_filters(v)
        except C.ConditionError as e:
            raise ValueError(str(e))

    @model_validator(mode="after")
    def _shape(self):
        if self.scope_type in ("all", "critical"):
            self.scope_id = None
        elif self.scope_id is None:
            raise ValueError(f"Choose the {self.scope_type.replace('_', ' ')}")
        if self.repeat_m < self.repeat_n:
            raise ValueError("M (evaluations) must be at least N (breaches)")
        if self.condition.get("combine", "each") != "each" and self.condition["kind"] != "metric":
            raise ValueError("combine applies to metric conditions only")
        return self


class RulePreviewIn(RuleIn):
    name: str = Field("preview", max_length=120)


class RuleOut(RuleIn):
    id: int
    scope_label: str | None = None
    condition_text: str | None = None
    mapped_severity: str | None = None
    last_run_at: datetime | None = None
    last_run_status: str | None = None
    firing: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
    model_config = {"from_attributes": True}


class RuleStateOut(BaseModel):
    object_key: str
    device_id: int | None = None
    device_label: str | None = None
    labels: dict = {}
    value: float | None = None
    history: str
    firing: bool
    updated_at: datetime

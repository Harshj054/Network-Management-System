"""Statistical (sigma) thresholds (Task 4.2)."""
from datetime import datetime

from pydantic import BaseModel, Field, model_validator


class BaselineProfileIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    enabled: bool = True
    metric_name: str = Field(..., min_length=1, max_length=100)
    scope_type: str = Field("all", pattern="^(all|critical|group|branch|device)$")
    scope_id: int | None = None
    target_pattern: str | None = Field(None, max_length=200)
    method: str = Field("hour_of_week", pattern="^(hour_of_week|rolling)$")
    resolution: str = Field("1h", pattern="^(5m|1h)$")
    lookback_days: int = Field(14, ge=1, le=90)
    evaluate_every_s: int = Field(300, ge=60, le=86400)
    polarity: str = Field("rising", pattern="^(rising|falling|both)$")
    sigma_set: float = Field(3.0, gt=0, le=10)
    sigma_reset: float = Field(2.0, ge=0, le=10)
    min_samples: int = Field(6, ge=2, le=10000)
    min_stddev: float = Field(0.0, ge=0)
    severity: str = Field("warning", pattern="^(critical|major|minor|warning)$")

    @model_validator(mode="after")
    def _shape(self):
        if self.scope_type in ("all", "critical"):
            self.scope_id = None
        elif self.scope_id is None:
            raise ValueError(f"Choose the {self.scope_type}")
        if self.sigma_reset > self.sigma_set:
            raise ValueError("The reset point must be at or inside the set point (reset σ ≤ set σ)")
        if self.target_pattern == "":
            self.target_pattern = None
        return self


class BaselineProfileOut(BaselineProfileIn):
    id: int
    scope_label: str | None = None
    series: int = 0
    firing: int = 0
    last_computed_at: datetime | None = None
    last_evaluated_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    model_config = {"from_attributes": True}

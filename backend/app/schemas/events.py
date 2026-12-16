"""Event ingestion and classification (Task 4.3)."""
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

from app.events.classify import validate_mapping
from app.events.jsonpath import PathError, parse
from app.models.event import CATEGORIES

_CAT = "^(" + "|".join(CATEGORIES) + ")$"


class EventSourceIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)
    enabled: bool = True
    kind: str = Field("push", pattern="^(push|poll)$")
    url: str | None = Field(None, max_length=1000)
    auth_type: str = Field("none", pattern="^(none|bearer|basic|header)$")
    auth_username: str | None = Field(None, max_length=200)
    auth_header: str | None = Field(None, max_length=100, pattern=r"^[A-Za-z0-9-]+$")
    # Write-only. None on update keeps the stored secret; "" removes it.
    secret: str | None = Field(None, max_length=4000)
    poll_interval_s: int = Field(300, ge=30, le=86400)
    items_path: str | None = Field(None, max_length=200)
    mapping: dict[str, Any] = Field(default_factory=dict)
    default_category: str | None = Field(None, pattern=_CAT)
    verify_tls: bool = True

    @field_validator("mapping")
    @classmethod
    def _mapping(cls, v):
        try:
            return validate_mapping(v)
        except (ValueError, PathError) as e:
            raise ValueError(str(e))

    @field_validator("items_path")
    @classmethod
    def _items(cls, v):
        if v:
            try:
                parse(v)
            except PathError as e:
                raise ValueError(str(e))
        return v or None

    @model_validator(mode="after")
    def _shape(self):
        if self.kind == "poll":
            if not self.url:
                raise ValueError("A polled source needs a URL")
            u = urlparse(self.url)
            if u.scheme not in ("http", "https") or not u.netloc:
                raise ValueError("The URL must be http:// or https://")
            if self.auth_type == "header" and not self.auth_header:
                raise ValueError("Name the header that carries the secret")
        return self


class EventSourceOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    enabled: bool
    kind: str
    api_key_prefix: str | None = None
    url: str | None = None
    auth_type: str
    auth_username: str | None = None
    auth_header: str | None = None
    has_secret: bool = False
    poll_interval_s: int
    items_path: str | None = None
    mapping: dict = {}
    default_category: str | None = None
    verify_tls: bool
    last_polled_at: datetime | None = None
    last_status: str | None = None
    last_error: str | None = None
    last_event_at: datetime | None = None
    events_24h: int = 0
    created_at: datetime | None = None
    model_config = {"from_attributes": True}


class EventSourceCreated(EventSourceOut):
    api_key: str | None = None      # shown once


class ClassificationRuleIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    enabled: bool = True
    priority: int = Field(100, ge=0, le=100000)
    source_id: int | None = None
    match_severities: list[str] | None = Field(None, max_length=20)
    message_regex: str | None = Field(None, max_length=200)
    host_regex: str | None = Field(None, max_length=200)
    match_fields: dict[str, str] = Field(default_factory=dict)
    action: str = Field("alarm", pattern="^(alarm|store|drop)$")
    set_severity: str | None = Field(None, pattern="^(critical|major|minor|warning|info)$")
    set_category: str | None = Field(None, pattern=_CAT)
    comment: str | None = Field(None, max_length=2000)

    @model_validator(mode="after")
    def _patterns(self):
        from app.alarms.suppression import compile_pattern
        for f in ("message_regex", "host_regex"):
            v = getattr(self, f)
            if v == "":
                setattr(self, f, None)
            elif v is not None:
                compile_pattern(v)
        for k in self.match_fields:
            parse(k if k.startswith("$") else f"$.{k}")
        if self.match_severities:
            self.match_severities = [s.strip().lower() for s in self.match_severities if s.strip()]
        return self


class ClassificationRuleOut(ClassificationRuleIn):
    id: int
    source_name: str | None = None
    created_at: datetime | None = None
    model_config = {"from_attributes": True}


class EventOut(BaseModel):
    id: int
    source_id: int | None = None
    source_name: str
    received_at: datetime
    occurred_at: datetime | None = None
    external_id: str | None = None
    device_id: int | None = None
    device_label: str | None = None
    host: str | None = None
    raw_severity: str | None = None
    severity: str
    category: str
    status: str
    message: str
    payload: dict = {}
    classification_rule_id: int | None = None
    action: str
    alert_id: int | None = None
    model_config = {"from_attributes": True}


class MappingTestIn(BaseModel):
    sample: Any
    items_path: str | None = None
    mapping: dict[str, Any] = Field(default_factory=dict)
    default_category: str | None = None
    source_id: int | None = None

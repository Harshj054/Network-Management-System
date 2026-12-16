"""Alarm pipeline settings and suppression rules (RFP #10, #13)."""
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, CheckConstraint, Column, DateTime, ForeignKey, Integer, String, Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


RULE_SCOPES = ("all", "group", "branch", "device")
RULE_ACTIONS = ("suppress", "drop")


class SuppressionRule(Base):
    """Hide (or discard) alarms that match, for a scope and an optional time span.

    Every filter is optional; an empty one matches everything. `drop` is
    counted (Redis `alarm:dropped:<id>`) but never stored.
    """
    __tablename__ = "suppression_rules"
    __table_args__ = (
        CheckConstraint("scope_type IN ('all','group','branch','device')",
                        name="ck_suppression_rule_scope"),
        CheckConstraint("action IN ('suppress','drop')", name="ck_suppression_rule_action"),
        CheckConstraint("(scope_type = 'all') = (scope_id IS NULL)",
                        name="ck_suppression_rule_scope_id"),
        CheckConstraint("char_length(message_regex) <= 200", name="ck_suppression_rule_regex_len"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    scope_type = Column(String(10), nullable=False, default="all", server_default="all")
    scope_id = Column(Integer, nullable=True)
    severities = Column(ARRAY(String(10)), nullable=True)
    sources = Column(ARRAY(String(20)), nullable=True)
    metric_names = Column(ARRAY(String(100)), nullable=True)
    message_regex = Column(Text, nullable=True)
    starts_at = Column(DateTime(timezone=True), nullable=True)
    ends_at = Column(DateTime(timezone=True), nullable=True)
    action = Column(String(10), nullable=False, default="suppress", server_default="suppress")
    comment = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)


class AlarmSettings(Base):
    """One row (id = 1): hold times, flood control and correlation."""
    __tablename__ = "alarm_settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_alarm_settings_single_row"),)

    id = Column(Integer, primary_key=True, default=1)
    hold_raise_seconds_default = Column(Integer, nullable=False, default=0, server_default="0")
    hold_clear_seconds_default = Column(Integer, nullable=False, default=0, server_default="0")
    # {"threshold": {"raise": 60, "clear": 120}, ...}. Syslog never holds.
    hold_overrides = Column(JSONB, nullable=False, default=dict, server_default="{}")
    flood_device_limit = Column(Integer, nullable=False, default=20, server_default="20")
    flood_device_window_s = Column(Integer, nullable=False, default=60, server_default="60")
    flood_global_limit = Column(Integer, nullable=False, default=200, server_default="200")
    flood_global_window_s = Column(Integer, nullable=False, default=60, server_default="60")
    flood_quiet_s = Column(Integer, nullable=False, default=120, server_default="120")
    correlation_enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    correlation_grace_s = Column(Integer, nullable=False, default=120, server_default="120")
    updated_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

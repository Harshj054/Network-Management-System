"""Rule engine (Task 4.1, RFP #12 a–g)."""
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, CheckConstraint, Column, DateTime, ForeignKey, Integer, SmallInteger, String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class Rule(Base):
    """A scoped rule. `condition` is versioned JSON (see app/rules/condition.py)."""
    __tablename__ = "rules"
    __table_args__ = (
        CheckConstraint("scope_type IN ('all','critical','group','branch','device','link_group')",
                        name="ck_rule_scope"),
        CheckConstraint("(scope_type IN ('all','critical')) = (scope_id IS NULL)",
                        name="ck_rule_scope_id"),
        CheckConstraint("severity IN ('error','warning','info')", name="ck_rule_severity"),
        CheckConstraint("repeat_n >= 1 AND repeat_m >= repeat_n AND repeat_m <= 60",
                        name="ck_rule_repeat"),
        CheckConstraint("evaluate_every_s BETWEEN 30 AND 86400", name="ck_rule_every"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    scope_type = Column(String(12), nullable=False, default="all", server_default="all")
    scope_id = Column(Integer, nullable=True)
    # [{"field": "vendor", "op": "eq", "value": "Cisco"}, ...], all must hold.
    device_filter = Column(JSONB, nullable=False, default=list, server_default="[]")
    condition = Column(JSONB, nullable=False)
    repeat_n = Column(SmallInteger, nullable=False, default=1, server_default="1")
    repeat_m = Column(SmallInteger, nullable=False, default=1, server_default="1")
    severity = Column(String(10), nullable=False, default="warning", server_default="warning")
    raise_message = Column(String(500), nullable=True)
    clear_message = Column(String(500), nullable=True)
    evaluate_every_s = Column(Integer, nullable=False, default=60, server_default="60")
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    last_run_status = Column(String(200), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)


class RuleState(Base):
    """N-of-M history per rule and object, so a restart keeps its count."""
    __tablename__ = "rule_states"

    rule_id = Column(Integer, ForeignKey("rules.id", ondelete="CASCADE"), primary_key=True)
    object_key = Column(String(300), primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=True)
    history = Column(String(60), nullable=False, default="", server_default="")  # '1'/'0', newest last
    firing = Column(Boolean, nullable=False, default=False, server_default="false")
    last_value = Column(JSONB, nullable=True)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)

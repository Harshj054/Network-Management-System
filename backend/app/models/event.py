"""Third-party events: sources, classification, the append-only log (Task 4.3)."""
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer,
    String, Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


CATEGORIES = ("performance", "capacity", "availability", "security", "configuration",
              "information", "other")


class EventSource(Base):
    __tablename__ = "event_sources"
    __table_args__ = (
        CheckConstraint("kind IN ('push','poll')", name="ck_event_source_kind"),
        CheckConstraint("auth_type IN ('none','bearer','basic','header')",
                        name="ck_event_source_auth"),
        CheckConstraint("poll_interval_s BETWEEN 30 AND 86400", name="ck_event_source_interval"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    kind = Column(String(4), nullable=False, default="push", server_default="push")
    # Push: sha256 of the API key; the key itself is shown once.
    api_key_hash = Column(String(64), nullable=True, unique=True)
    api_key_prefix = Column(String(16), nullable=True)
    # Poll
    url = Column(String(1000), nullable=True)
    auth_type = Column(String(8), nullable=False, default="none", server_default="none")
    auth_username = Column(String(200), nullable=True)
    auth_header = Column(String(100), nullable=True)
    secret_encrypted = Column(Text, nullable=True)            # Fernet (security.encrypt_value)
    poll_interval_s = Column(Integer, nullable=False, default=300, server_default="300")
    items_path = Column(String(200), nullable=True)             # "$.data.items[*]"
    # {"message": "$.title", "severity": "$.level", "host": "$.host", ...}
    mapping = Column(JSONB, nullable=False, default=dict, server_default="{}")
    default_category = Column(String(16), nullable=True)
    verify_tls = Column(Boolean, nullable=False, default=True, server_default="true")
    last_polled_at = Column(DateTime(timezone=True), nullable=True)
    last_status = Column(String(20), nullable=True)
    last_error = Column(Text, nullable=True)
    last_event_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)


class ClassificationRule(Base):
    """First match by priority decides severity, category and what happens."""
    __tablename__ = "classification_rules"
    __table_args__ = (
        CheckConstraint("action IN ('alarm','store','drop')", name="ck_classif_action"),
        CheckConstraint("set_severity IS NULL OR set_severity IN "
                        "('critical','major','minor','warning','info')", name="ck_classif_sev"),
        CheckConstraint("char_length(message_regex) <= 200", name="ck_classif_regex_len"),
        Index("ix_classification_rules_order", "priority", "id"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    priority = Column(Integer, nullable=False, default=100, server_default="100")
    source_id = Column(Integer, ForeignKey("event_sources.id", ondelete="CASCADE"), nullable=True)
    match_severities = Column(ARRAY(String(30)), nullable=True)   # raw values, case-insensitive
    message_regex = Column(Text, nullable=True)
    host_regex = Column(Text, nullable=True)
    match_fields = Column(JSONB, nullable=False, default=dict, server_default="{}")
    action = Column(String(5), nullable=False, default="alarm", server_default="alarm")
    set_severity = Column(String(10), nullable=True)
    set_category = Column(String(16), nullable=True)
    comment = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)


class Event(Base):
    """Append-only: a trigger refuses UPDATE. Kept apart from active alarms."""
    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_received", "received_at"),
        Index("ix_events_source_received", "source_id", "received_at"),
        Index("ix_events_device_received", "device_id", "received_at"),
    )

    id = Column(BigInteger, primary_key=True)
    source_id = Column(Integer, nullable=True)                  # no FK: history outlives sources
    source_name = Column(String(120), nullable=False)
    received_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    occurred_at = Column(DateTime(timezone=True), nullable=True)
    external_id = Column(String(200), nullable=True)
    device_id = Column(Integer, nullable=True)
    host = Column(String(255), nullable=True)
    raw_severity = Column(String(30), nullable=True)
    severity = Column(String(10), nullable=False)
    category = Column(String(16), nullable=False)
    status = Column(String(10), nullable=False, default="problem")   # problem | resolved
    message = Column(Text, nullable=False)
    payload = Column(JSONB, nullable=False, default=dict)
    classification_rule_id = Column(Integer, nullable=True)
    action = Column(String(8), nullable=False)       # alarm | cleared | stored | dropped
    alert_id = Column(Integer, nullable=True)

"""Notification dispatch: channels, policies, the delivery log, pop-ups (Task 5.1).

A *channel* is one way of telling someone: a UI pop-up, an audio alert, an
allow-listed script, an SNMP v2c trap or a webhook. Email and SMS have named
slots (`kind` accepts them) but no delivery: creating one is refused until
they are built.

A *policy* says which alarms, when (IST days and hours), to whom, through
which channels, with escalation steps and throttling. Every attempt, sent or
not, is a row in `notification_log`.
"""
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String,
    Text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


CHANNEL_KINDS = ("popup", "audio", "script", "snmp_trap", "webhook", "email", "sms")
EVENTS = ("raised", "acknowledged", "assigned", "response_overdue", "overdue", "cleared")
LOG_STATUSES = ("pending", "sent", "failed", "throttled", "skipped")


class NotificationChannel(Base):
    __tablename__ = "notification_channels"
    __table_args__ = (
        CheckConstraint("kind IN ('popup','audio','script','snmp_trap','webhook','email','sms')",
                        name="ck_notification_channel_kind"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    kind = Column(String(10), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    # Kind-specific settings; see app/notify/channels.py for each shape.
    config = Column(JSONB, nullable=False, default=dict, server_default="{}")
    # Webhook auth header value / trap community, Fernet-encrypted. Write-only.
    secret_encrypted = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)


class NotificationPolicy(Base):
    """Which alarms, when, to whom, through what, escalating how."""
    __tablename__ = "notification_policies"
    __table_args__ = (
        CheckConstraint("scope_type IN ('all','critical','group','branch','device')",
                        name="ck_notification_policy_scope"),
        CheckConstraint("throttle_minutes >= 0", name="ck_notification_policy_throttle"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    priority = Column(Integer, nullable=False, default=100, server_default="100")
    # Later policies are not tried once this one matches.
    stop_on_match = Column(Boolean, nullable=False, default=False, server_default="false")
    scope_type = Column(String(10), nullable=False, default="all", server_default="all")
    scope_id = Column(Integer, nullable=True)
    severities = Column(ARRAY(String(10)), nullable=True)
    sources = Column(ARRAY(String(20)), nullable=True)
    categories = Column(ARRAY(String(16)), nullable=True)
    on_events = Column(ARRAY(String(16)), nullable=False, default=lambda: ["raised"],
                       server_default="{raised}")
    # [{"days": [0..6 Mon=0], "start": "HH:MM", "end": "HH:MM"}] in IST; empty = always.
    schedule = Column(JSONB, nullable=False, default=list, server_default="[]")
    user_ids = Column(ARRAY(Integer), nullable=False, default=list, server_default="{}")
    team_ids = Column(ARRAY(Integer), nullable=False, default=list, server_default="{}")
    notify_assignee = Column(Boolean, nullable=False, default=False, server_default="false")
    # [{"delay_minutes": 0, "channel_ids": [..], "user_ids": [..], "team_ids": [..],
    #   "until": "acknowledged"|"cleared"}]; step 0 is immediate.
    steps = Column(JSONB, nullable=False, default=list, server_default="[]")
    # At most one notice per device per this many minutes (0 = no limit).
    throttle_minutes = Column(Integer, nullable=False, default=0, server_default="0")
    max_per_hour = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)


class NotificationLog(Base):
    """One delivery attempt per (policy, channel, alarm, event, step, ref).

    The unique index makes dispatch idempotent: the K4 listener and the sweep
    may both see an alarm, and only the first claims the row.
    """
    __tablename__ = "notification_log"
    __table_args__ = (
        Index("uq_notification_log_claim", "policy_id", "channel_id", "alert_id", "event",
              "step", "ref", unique=True),
        Index("ix_notification_log_at", "at"),
        Index("ix_notification_log_throttle", "policy_id", "device_id", "at"),
        Index("ix_notification_log_retry", "status", "next_try_at"),
    )

    id = Column(BigInteger, primary_key=True)
    at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    policy_id = Column(Integer, ForeignKey("notification_policies.id", ondelete="SET NULL"),
                       nullable=True)
    channel_id = Column(Integer, ForeignKey("notification_channels.id", ondelete="SET NULL"),
                        nullable=True)
    alert_id = Column(Integer, ForeignKey("active_alerts.id", ondelete="SET NULL"),
                      nullable=True)
    device_id = Column(Integer, nullable=True)
    event = Column(String(16), nullable=False)
    step = Column(Integer, nullable=False, default=0)
    ref = Column(String(40), nullable=False, default="")
    kind = Column(String(10), nullable=False)
    status = Column(String(10), nullable=False, default="pending")
    attempts = Column(Integer, nullable=False, default=0)
    next_try_at = Column(DateTime(timezone=True), nullable=True)
    recipients = Column(ARRAY(Integer), nullable=False, default=list)
    detail = Column(JSONB, nullable=False, default=dict)
    error = Column(Text, nullable=True)


class NotificationInbox(Base):
    """A pop-up or audio alert for one person, shown until acknowledged."""
    __tablename__ = "notification_inbox"
    __table_args__ = (
        Index("ix_notification_inbox_user_open", "user_id", "acknowledged_at"),
        CheckConstraint("kind IN ('popup','audio')", name="ck_notification_inbox_kind"),
    )

    id = Column(BigInteger, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    log_id = Column(BigInteger, ForeignKey("notification_log.id", ondelete="SET NULL"),
                    nullable=True)
    alert_id = Column(Integer, ForeignKey("active_alerts.id", ondelete="SET NULL"),
                      nullable=True)
    kind = Column(String(6), nullable=False)
    severity = Column(String(10), nullable=False)
    title = Column(String(200), nullable=False)
    message = Column(Text, nullable=False)
    sound = Column(String(20), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    acknowledged_at = Column(DateTime(timezone=True), nullable=True)


class NotificationPreference(Base):
    """A person's own audio settings, per severity."""
    __tablename__ = "notification_preferences"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    muted = Column(Boolean, nullable=False, default=False, server_default="false")
    # {"critical": {"enabled": true, "sound": "siren", "volume": 0.8}, ...}
    audio = Column(JSONB, nullable=False, default=dict, server_default="{}")
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)

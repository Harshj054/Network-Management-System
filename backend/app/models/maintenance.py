"""Maintenance windows (Task 3.1, RFP #20).

A window is what a person schedules; an occurrence is one concrete span of
it. Occurrences are materialised (a few weeks ahead) so the K3 check, the
SLA clock and the calendar all read the same rows, and they keep a copy of
the window's scope and effects: a past occurrence is evidence for an SLA
figure and must not change when someone edits or deletes the window later.
"""
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, Index,
    Integer, SmallInteger, String, Text,
)
from sqlalchemy.dialects.postgresql import ARRAY

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


SCOPES = ("device", "group", "branch", "all")
RECURRENCES = ("none", "daily", "weekly", "monthly")


class MaintenanceWindow(Base):
    __tablename__ = "maintenance_windows"
    __table_args__ = (
        CheckConstraint("scope_type IN ('device','group','branch','all')",
                        name="ck_maint_scope"),
        CheckConstraint("(scope_type = 'all') = (scope_ids IS NULL)", name="ck_maint_scope_ids"),
        CheckConstraint("recurrence IN ('none','daily','weekly','monthly')",
                        name="ck_maint_recurrence"),
        CheckConstraint("duration_minutes BETWEEN 1 AND 10080", name="ck_maint_duration"),
        CheckConstraint("interval >= 1 AND interval <= 52", name="ck_maint_interval"),
        CheckConstraint("suppress_polling OR suppress_alarms OR pause_sla",
                        name="ck_maint_does_something"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    scope_type = Column(String(10), nullable=False)
    scope_ids = Column(ARRAY(Integer), nullable=True)
    # NULL: the whole device. Otherwise only these collection components
    # (availability, system, interfaces, storage, ...).
    components = Column(ARRAY(String(20)), nullable=True)
    suppress_polling = Column(Boolean, nullable=False, default=True, server_default="true")
    suppress_alarms = Column(Boolean, nullable=False, default=True, server_default="true")
    pause_sla = Column(Boolean, nullable=False, default=True, server_default="true")

    # First (or only) start, in UTC. Recurrences repeat its IST wall-clock time.
    starts_at = Column(DateTime(timezone=True), nullable=False)
    duration_minutes = Column(Integer, nullable=False)
    recurrence = Column(String(10), nullable=False, default="none", server_default="none")
    interval = Column(SmallInteger, nullable=False, default=1, server_default="1")
    weekdays = Column(ARRAY(SmallInteger), nullable=True)      # 0 = Monday (weekly)
    month_day = Column(SmallInteger, nullable=True)            # 1..31, -1 = last (monthly)
    until_date = Column(Date, nullable=True)                   # IST date, inclusive
    occurrence_count = Column(Integer, nullable=True)
    timezone = Column(String(40), nullable=False, default="Asia/Kolkata",
                      server_default="Asia/Kolkata")

    reason = Column(Text, nullable=True)            # change ticket, free text
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)


class MaintenanceOccurrence(Base):
    __tablename__ = "maintenance_occurrences"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ck_maint_occ_span"),
        Index("ix_maint_occ_span", "starts_at", "ends_at"),
        Index("ix_maint_occ_window", "window_id", "starts_at"),
    )

    id = Column(BigInteger, primary_key=True)
    window_id = Column(Integer, ForeignKey("maintenance_windows.id", ondelete="SET NULL"),
                       nullable=True)
    name = Column(String(120), nullable=False)
    starts_at = Column(DateTime(timezone=True), nullable=False)
    ends_at = Column(DateTime(timezone=True), nullable=False)
    scope_type = Column(String(10), nullable=False)
    scope_ids = Column(ARRAY(Integer), nullable=True)
    components = Column(ARRAY(String(20)), nullable=True)
    suppress_polling = Column(Boolean, nullable=False)
    suppress_alarms = Column(Boolean, nullable=False)
    pause_sla = Column(Boolean, nullable=False)
    ended_early_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)


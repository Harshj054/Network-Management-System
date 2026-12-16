"""How often each part of each device is polled (RFP #18, #19).

A policy attaches either a fixed interval or a time-based profile to a
scope: the whole estate, a group, a branch, the devices marked critical, one
device, or one interface or mount of a device. The poller resolves the most
specific policy for every (device, component, target) and polls on that.
See app/collection/policy.py for the precedence rules.
"""
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, CheckConstraint, Column, DateTime, ForeignKey, Integer, SmallInteger,
    String, Text, Time,
)
from sqlalchemy.orm import relationship

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


SCOPE_TYPES = ("global", "group", "branch", "critical", "device")


class PollingProfile(Base):
    """A reusable weekly schedule: windows with their own interval, and a
    default for every time outside them ("non-business hours")."""
    __tablename__ = "polling_profiles"

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    # IANA name. Windows are read in this zone, not the server's (UTC).
    timezone = Column(String(64), nullable=False, default="Asia/Kolkata",
                      server_default="Asia/Kolkata")
    # Interval outside every window. NULL: do not poll outside the windows.
    default_interval_seconds = Column(Integer, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    windows = relationship(
        "PollingProfileWindow", back_populates="profile",
        cascade="all, delete-orphan", lazy="selectin",
        order_by="PollingProfileWindow.position",
    )


class PollingProfileWindow(Base):
    """One recurring time range of a profile, e.g. Mon-Fri 09:00-18:00."""
    __tablename__ = "polling_profile_windows"
    __table_args__ = (
        CheckConstraint("days > 0 AND days < 128", name="ck_polling_window_days"),
    )

    id = Column(Integer, primary_key=True)
    profile_id = Column(Integer, ForeignKey("polling_profiles.id", ondelete="CASCADE"),
                        nullable=False, index=True)
    name = Column(String(60), nullable=False)
    # Bitmask, Monday = 1 ... Sunday = 64.
    days = Column(SmallInteger, nullable=False)
    # Local wall-clock times in the profile's zone. end <= start crosses midnight.
    start_local = Column(Time, nullable=False)
    end_local = Column(Time, nullable=False)
    # NULL: do not poll during this window.
    interval_seconds = Column(Integer, nullable=True)
    # The first matching window wins, so overlaps resolve predictably.
    position = Column(SmallInteger, nullable=False, default=0)

    profile = relationship("PollingProfile", back_populates="windows")


class PollingPolicy(Base):
    __tablename__ = "polling_policies"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('global','group','branch','critical','device')",
            name="ck_polling_policy_scope_type",
        ),
        CheckConstraint(
            "(scope_type IN ('global','critical')) = (scope_id IS NULL)",
            name="ck_polling_policy_scope_id",
        ),
        CheckConstraint(
            "target IS NULL OR (scope_type = 'device' AND component IN ('interfaces','storage'))",
            name="ck_polling_policy_target",
        ),
        CheckConstraint(
            "NOT enabled OR ((interval_seconds IS NULL) <> (profile_id IS NULL))",
            name="ck_polling_policy_one_source",
        ),
    )

    id = Column(Integer, primary_key=True)
    scope_type = Column(String(10), nullable=False)
    # No foreign key: the table it points at depends on scope_type. Rows of
    # deleted devices, groups and branches are removed by the API when the
    # object goes, and swept by the poller in case that was cut short.
    scope_id = Column(Integer, nullable=True)
    component = Column(String(16), nullable=False)       # 'all' or a component key
    target = Column(String(255), nullable=True)           # interface or mount label
    interval_seconds = Column(Integer, nullable=True)
    profile_id = Column(Integer, ForeignKey("polling_profiles.id", ondelete="RESTRICT"),
                        nullable=True, index=True)
    # False: do not poll this scope/component/target at all.
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    profile = relationship("PollingProfile", lazy="selectin")

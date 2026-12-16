"""Threshold model v2 (RFP #5, #8, #11).

A *profile* is a reusable set of levels for one metric: for each severity a
set point that raises it and a reset point that clears it (hysteresis). A
*binding* attaches a profile to a scope -- the estate, the critical devices,
a group, a branch, a device, or one interface or mount of a device -- or
switches alarming off there (`mode = 'disable'`). The most specific binding
wins, with the same precedence as polling policies; see app/alarms/thresholds.py.
"""
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Integer, String, Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


POLARITIES = ("rising", "falling")
LEVEL_SEVERITIES = ("critical", "major", "minor", "warning")
BINDING_SCOPES = ("global", "critical", "group", "branch", "device")
BINDING_MODES = ("apply", "disable")


class ThresholdProfile(Base):
    __tablename__ = "threshold_profiles"
    __table_args__ = (
        CheckConstraint("polarity IN ('rising','falling')", name="ck_threshold_profile_polarity"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    metric_name = Column(String(100), nullable=False)
    polarity = Column(String(10), nullable=False, default="rising", server_default="rising")
    # NULL: the default template (app/alarms/threshold_eval.py).
    set_message = Column(Text, nullable=True)
    reset_message = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    levels = relationship("ThresholdLevel", back_populates="profile",
                          cascade="all, delete-orphan", lazy="selectin")


class ThresholdLevel(Base):
    __tablename__ = "threshold_levels"
    __table_args__ = (
        UniqueConstraint("profile_id", "severity", name="uq_threshold_level_severity"),
        CheckConstraint("severity IN ('critical','major','minor','warning')",
                        name="ck_threshold_level_severity"),
    )

    id = Column(Integer, primary_key=True)
    profile_id = Column(Integer, ForeignKey("threshold_profiles.id", ondelete="CASCADE"),
                        nullable=False, index=True)
    severity = Column(String(10), nullable=False)
    set_value = Column(Float, nullable=False)
    reset_value = Column(Float, nullable=False)

    profile = relationship("ThresholdProfile", back_populates="levels")


class ThresholdBinding(Base):
    __tablename__ = "threshold_bindings"
    __table_args__ = (
        CheckConstraint("scope_type IN ('global','critical','group','branch','device')",
                        name="ck_threshold_binding_scope"),
        CheckConstraint("mode IN ('apply','disable')", name="ck_threshold_binding_mode"),
        CheckConstraint("mode = 'disable' OR profile_id IS NOT NULL",
                        name="ck_threshold_binding_profile"),
        CheckConstraint("target IS NULL OR scope_type = 'device'",
                        name="ck_threshold_binding_target"),
        CheckConstraint("(scope_type IN ('global','critical')) = (scope_id IS NULL)",
                        name="ck_threshold_binding_scope_id"),
        # Unique on (metric_name, scope_type, coalesce(scope_id, 0),
        # coalesce(target, '')): an expression index, created in the migration.
    )

    id = Column(Integer, primary_key=True)
    # RESTRICT: a profile in use cannot be deleted (the API answers 409).
    profile_id = Column(Integer, ForeignKey("threshold_profiles.id", ondelete="RESTRICT"),
                        nullable=True, index=True)
    scope_type = Column(String(10), nullable=False)
    scope_id = Column(Integer, nullable=True)
    # An exact interface name or mount path; device scope only.
    target = Column(String(255), nullable=True)
    metric_name = Column(String(100), nullable=False)
    mode = Column(String(10), nullable=False, default="apply", server_default="apply")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    profile = relationship("ThresholdProfile", lazy="selectin")

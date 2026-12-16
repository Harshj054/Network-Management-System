"""SLA targets (Task 3.2, RFP #6) and primary/secondary link SLAs (Task 3.3, RFP #21)."""
from datetime import datetime, time, timezone

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Index,
    Integer, SmallInteger, String, Text, Time, UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import relationship

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


SLA_SCOPES = ("all", "critical", "group", "branch", "device")
SLA_PERIODS = ("week", "month", "quarter")
SLA_CALENDARS = ("24x7", "business")
SLA_STATES = ("ok", "warning", "breached", "no_data")


class SlaDefinition(Base):
    __tablename__ = "sla_definitions"
    __table_args__ = (
        CheckConstraint("scope_type IN ('all','critical','group','branch','device')",
                        name="ck_sla_scope"),
        CheckConstraint("(scope_type IN ('all','critical')) = (scope_id IS NULL)",
                        name="ck_sla_scope_id"),
        CheckConstraint("period IN ('week','month','quarter')", name="ck_sla_period"),
        CheckConstraint("calendar IN ('24x7','business')", name="ck_sla_calendar"),
        CheckConstraint("availability_target_pct IS NULL OR "
                        "(availability_target_pct > 0 AND availability_target_pct <= 100)",
                        name="ck_sla_target"),
        CheckConstraint("warning_budget_pct BETWEEN 1 AND 100", name="ck_sla_warning"),
        CheckConstraint("business_end > business_start", name="ck_sla_hours"),
        CheckConstraint("breach_severity IN ('critical','major','minor','warning')",
                        name="ck_sla_breach_severity"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    scope_type = Column(String(10), nullable=False)
    scope_id = Column(Integer, nullable=True)
    period = Column(String(10), nullable=False, default="month", server_default="month")
    calendar = Column(String(10), nullable=False, default="24x7", server_default="24x7")
    business_days = Column(ARRAY(SmallInteger), nullable=False,
                           default=lambda: [0, 1, 2, 3, 4], server_default="{0,1,2,3,4}")
    business_start = Column(Time, nullable=False, default=time(9, 0), server_default="09:00")
    business_end = Column(Time, nullable=False, default=time(18, 0), server_default="18:00")
    availability_target_pct = Column(Float, nullable=True)
    warning_budget_pct = Column(Integer, nullable=False, default=80, server_default="80")
    alarms_enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    breach_severity = Column(String(10), nullable=False, default="major", server_default="major")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)

    targets = relationship("SlaPerformanceTarget", cascade="all, delete-orphan",
                           order_by="SlaPerformanceTarget.id", lazy="selectin",
                           passive_deletes=True)


class SlaPerformanceTarget(Base):
    """`metric comparator value` must hold in at least `required_pct` of the
    5-minute intervals of the SLA calendar."""
    __tablename__ = "sla_performance_targets"
    __table_args__ = (
        CheckConstraint("comparator IN ('<=','>=')", name="ck_sla_perf_comparator"),
        CheckConstraint("required_pct > 0 AND required_pct <= 100", name="ck_sla_perf_required"),
        UniqueConstraint("sla_id", "metric_name", name="uq_sla_perf_metric"),
    )

    id = Column(Integer, primary_key=True)
    sla_id = Column(Integer, ForeignKey("sla_definitions.id", ondelete="CASCADE"),
                    nullable=False, index=True)
    metric_name = Column(String(100), nullable=False)
    comparator = Column(String(2), nullable=False, default="<=", server_default="<=")
    target_value = Column(Float, nullable=False)
    required_pct = Column(Float, nullable=False, default=95.0, server_default="95")


class SlaStatus(Base):
    """One device's standing against one SLA target for one period.

    Rewritten by the evaluator while the period is open, then left as the
    record of that period. `device_id` NULL is the scope's summary row.
    """
    __tablename__ = "sla_status"
    __table_args__ = (
        CheckConstraint("state IN ('ok','warning','breached','no_data')", name="ck_sla_status_state"),
        Index("uq_sla_status_key", "sla_id", text("coalesce(device_id, 0)"), "target",
              "period_start", unique=True),
        Index("ix_sla_status_device", "device_id", "period_start"),
    )

    id = Column(BigInteger, primary_key=True)
    sla_id = Column(Integer, ForeignKey("sla_definitions.id", ondelete="CASCADE"), nullable=False)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=True)
    target = Column(String(100), nullable=False)            # 'availability' or a metric
    period_start = Column(DateTime(timezone=True), nullable=False)
    period_end = Column(DateTime(timezone=True), nullable=False)
    target_pct = Column(Float, nullable=False)
    compliance_pct = Column(Float, nullable=True)
    measured_seconds = Column(Float, nullable=False, default=0)
    bad_seconds = Column(Float, nullable=False, default=0)
    excluded_seconds = Column(Float, nullable=False, default=0)
    budget_seconds = Column(Float, nullable=False, default=0)
    budget_remaining_seconds = Column(Float, nullable=False, default=0)
    budget_used_pct = Column(Float, nullable=True)
    state = Column(String(10), nullable=False)
    detail = Column(JSONB, nullable=True)
    evaluated_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)


# ── Task 3.3 ───────────────────────────────────────────────────────────────

LINK_ROLES = ("primary", "secondary", "backup")


class InterfaceStateChange(Base):
    """One row per change of an interface's ifOperStatus, never one per poll."""
    __tablename__ = "interface_state_changes"
    __table_args__ = (
        Index("ix_iface_state_series", "device_id", "interface", "changed_at"),
    )

    id = Column(BigInteger, primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    interface = Column(String(255), nullable=False)
    state = Column(String(20), nullable=False)               # up | down | dormant | ...
    oper_status = Column(SmallInteger, nullable=True)
    previous_state = Column(String(20), nullable=True)
    changed_at = Column(DateTime(timezone=True), nullable=False)


class LinkGroup(Base):
    __tablename__ = "link_groups"
    __table_args__ = (
        CheckConstraint("combined_target_pct IS NULL OR "
                        "(combined_target_pct > 0 AND combined_target_pct <= 100)",
                        name="ck_link_group_target"),
        CheckConstraint("period IN ('week','month','quarter')", name="ck_link_group_period"),
        CheckConstraint("down_severity IN ('critical','major','minor','warning')",
                        name="ck_link_group_severity"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    site = Column(String(120), nullable=True)
    description = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    period = Column(String(10), nullable=False, default="month", server_default="month")
    combined_target_pct = Column(Float, nullable=True)        # internal SLA
    alarm_all_down = Column(Boolean, nullable=False, default=True, server_default="true")
    down_severity = Column(String(10), nullable=False, default="critical",
                           server_default="critical")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)

    members = relationship("LinkGroupMember", cascade="all, delete-orphan",
                           order_by="LinkGroupMember.position", lazy="selectin",
                           passive_deletes=True)


class LinkGroupMember(Base):
    __tablename__ = "link_group_members"
    __table_args__ = (
        CheckConstraint("role IN ('primary','secondary','backup')", name="ck_link_member_role"),
        CheckConstraint("target_pct IS NULL OR (target_pct > 0 AND target_pct <= 100)",
                        name="ck_link_member_target"),
        UniqueConstraint("link_group_id", "device_id", "interface", name="uq_link_member"),
    )

    id = Column(Integer, primary_key=True)
    link_group_id = Column(Integer, ForeignKey("link_groups.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False,
                       index=True)
    interface = Column(String(255), nullable=False)
    role = Column(String(10), nullable=False, default="primary", server_default="primary")
    position = Column(SmallInteger, nullable=False, default=0, server_default="0")
    isp_name = Column(String(120), nullable=True)
    circuit_id = Column(String(120), nullable=True)
    target_pct = Column(Float, nullable=True)                 # the ISP's contracted SLA

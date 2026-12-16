"""Alarm workflow: teams, assignment, deadlines, stakeholders, activity (Task 4.4)."""
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String,
    Text, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import relationship

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


IMPACTS = ("high", "medium", "low")


class Team(Base):
    __tablename__ = "teams"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)

    members = relationship("TeamMember", cascade="all, delete-orphan", lazy="selectin",
                           passive_deletes=True, order_by="TeamMember.id")


class TeamMember(Base):
    __tablename__ = "team_members"
    __table_args__ = (
        UniqueConstraint("team_id", "user_id", name="uq_team_member"),
        CheckConstraint("role IN ('member','lead')", name="ck_team_member_role"),
    )

    id = Column(Integer, primary_key=True)
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="CASCADE"), nullable=False,
                     index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
                     index=True)
    role = Column(String(6), nullable=False, default="member", server_default="member")


_SCOPE_CHECK = "scope_type IN ('all','critical','group','branch','device')"


class AssignmentRule(Base):
    """First match by priority assigns a new alarm to a team and/or a person."""
    __tablename__ = "assignment_rules"
    __table_args__ = (
        CheckConstraint(_SCOPE_CHECK, name="ck_assign_scope"),
        CheckConstraint("team_id IS NOT NULL OR user_id IS NOT NULL", name="ck_assign_target"),
        CheckConstraint("set_impact IS NULL OR set_impact IN ('high','medium','low')",
                        name="ck_assign_impact"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    priority = Column(Integer, nullable=False, default=100, server_default="100")
    scope_type = Column(String(10), nullable=False, default="all", server_default="all")
    scope_id = Column(Integer, nullable=True)
    severities = Column(ARRAY(String(10)), nullable=True)
    sources = Column(ARRAY(String(20)), nullable=True)
    categories = Column(ARRAY(String(16)), nullable=True)
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="CASCADE"), nullable=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    set_impact = Column(String(6), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)


class DeadlinePolicy(Base):
    """Response and resolution targets per severity and impact."""
    __tablename__ = "deadline_policies"
    __table_args__ = (
        UniqueConstraint("severity", "impact", name="uq_deadline_policy"),
        CheckConstraint("severity IN ('critical','major','minor','warning')",
                        name="ck_deadline_severity"),
        CheckConstraint("impact IN ('high','medium','low')", name="ck_deadline_impact"),
        CheckConstraint("response_minutes > 0 AND resolution_minutes >= response_minutes",
                        name="ck_deadline_minutes"),
    )

    id = Column(Integer, primary_key=True)
    severity = Column(String(10), nullable=False)
    impact = Column(String(6), nullable=False)
    response_minutes = Column(Integer, nullable=False)
    resolution_minutes = Column(Integer, nullable=False)


class StakeholderRule(Base):
    """Who should be told about which alarms. Recorded only: delivery is Task 5.1."""
    __tablename__ = "stakeholder_rules"
    __table_args__ = (
        CheckConstraint(_SCOPE_CHECK, name="ck_stakeholder_scope"),
        CheckConstraint("team_id IS NOT NULL OR user_id IS NOT NULL",
                        name="ck_stakeholder_target"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    scope_type = Column(String(10), nullable=False, default="all", server_default="all")
    scope_id = Column(Integer, nullable=True)
    severities = Column(ARRAY(String(10)), nullable=True)
    sources = Column(ARRAY(String(20)), nullable=True)
    # raised | assigned | overdue | resolved
    on_events = Column(ARRAY(String(10)), nullable=False, default=lambda: ["raised"],
                       server_default="{raised}")
    team_id = Column(Integer, ForeignKey("teams.id", ondelete="CASCADE"), nullable=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)


class AlarmActivity(Base):
    """The alarm's own timeline: raised, acknowledged, assigned, notes, overdue, resolved."""
    __tablename__ = "alarm_activity"
    __table_args__ = (Index("ix_alarm_activity_alert", "alert_id", "at"),)

    id = Column(BigInteger, primary_key=True)
    alert_id = Column(Integer, ForeignKey("active_alerts.id", ondelete="CASCADE"),
                      nullable=False)
    at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)
    actor_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor = Column(String(60), nullable=False)          # username or "system"
    kind = Column(String(16), nullable=False)
    note = Column(Text, nullable=True)
    detail = Column(JSONB, nullable=False, default=dict)

"""Alarms: one row per problem, from raise until clear (RFP #10, #11, #13).

A row is open while `resolved_at` is NULL. Open rows are either `active`
(shown, counted) or `suppressed` (stored, shown only on the Suppressed tab,
never counted -- see app/alarms/queries.py). Cleared rows keep the state
`cleared` and say why in `cleared_reason`.

`dedup_key` names the problem, not the occurrence: a repeat of the same
problem while its row is open bumps `count` instead of adding a row. At
most one open row per key (unique partial index).
"""
from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


STATES = ("active", "suppressed", "cleared")
CLEARED_REASONS = ("condition", "manual", "parent_cleared", "expired")


class ActiveAlert(Base):
    __tablename__ = "active_alerts"

    id = Column(Integer, primary_key=True, index=True)
    # NULL only for the estate-wide flood summary, which belongs to no device.
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=True)
    alert_rule_id = Column(Integer, ForeignKey("alert_rules.id", ondelete="SET NULL"), nullable=True)
    message = Column(Text, nullable=False)
    severity = Column(String(20), nullable=False, default="warning")
    triggered_at = Column(DateTime(timezone=True), default=_utcnow)
    resolved_at = Column(DateTime(timezone=True), nullable=True)

    # K1 (step 2.0)
    source = Column(String(20), nullable=False, default="rule", server_default="rule")
    dedup_key = Column(String(200), nullable=True)
    labels = Column(JSONB, nullable=False, default=dict, server_default="{}")
    metric_name = Column(String(100), nullable=True)
    value = Column(Float, nullable=True)

    # Pipeline (Task 2.1)
    state = Column(String(12), nullable=False, default="active", server_default="active")
    count = Column(Integer, nullable=False, default=1, server_default="1")
    first_seen_at = Column(DateTime(timezone=True), nullable=True, default=_utcnow)
    last_seen_at = Column(DateTime(timezone=True), nullable=True, default=_utcnow)
    parent_alert_id = Column(Integer, ForeignKey("active_alerts.id", ondelete="SET NULL"),
                             nullable=True, index=True)
    suppressed_by = Column(String(60), nullable=True)
    cleared_reason = Column(String(20), nullable=True)
    # What the source said when it cleared, e.g. "CPU back to 68 % (< 70 %)".
    clear_message = Column(Text, nullable=True)
    # Acknowledging marks the alarm as owned; it stays open until the
    # condition clears or someone clears it by hand.
    acknowledged_at = Column(DateTime(timezone=True), nullable=True)
    acknowledged_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    # Workflow (Task 4.4)
    impact = Column(String(6), nullable=True)
    assignee_team_id = Column(Integer, ForeignKey("teams.id", ondelete="SET NULL", name="fk_active_alerts_team"), nullable=True)
    assignee_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_active_alerts_assignee"), nullable=True)
    assigned_at = Column(DateTime(timezone=True), nullable=True)
    response_due_at = Column(DateTime(timezone=True), nullable=True)
    due_at = Column(DateTime(timezone=True), nullable=True)
    overdue_at = Column(DateTime(timezone=True), nullable=True)
    workflow_at = Column(DateTime(timezone=True), nullable=True)   # enriched by workflow.py
    # Event category (Task 4.3): performance, availability, security, ...
    category = Column(String(16), nullable=True)

    @property
    def lifecycle(self) -> str:
        """new → acknowledged → assigned → resolved."""
        if self.resolved_at is not None:
            return "resolved"
        if self.assignee_user_id is not None or self.assignee_team_id is not None:
            return "assigned"
        if self.acknowledged_at is not None:
            return "acknowledged"
        return "new"

    @property
    def acknowledged(self) -> bool:
        return self.acknowledged_at is not None

    @property
    def is_open(self) -> bool:
        return self.resolved_at is None

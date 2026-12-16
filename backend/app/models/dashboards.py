"""Task 9.1: custom dashboards, their widgets and KPI definitions."""
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from app.core.database import Base


def _now():
    return datetime.now(timezone.utc)


class Dashboard(Base):
    __tablename__ = "dashboards"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    shared = Column(Boolean, nullable=False, default=False, server_default="false")
    # Dashboard-wide filters: fixed values, plus which ones a viewer may change.
    filters = Column(JSONB, nullable=False, default=dict, server_default="{}")
    columns = Column(Integer, nullable=False, default=12, server_default="12")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)

    widgets = relationship("DashboardWidget", back_populates="dashboard",
                           cascade="all, delete-orphan", order_by="DashboardWidget.id")


class DashboardWidget(Base):
    __tablename__ = "dashboard_widgets"

    id = Column(Integer, primary_key=True)
    dashboard_id = Column(Integer, ForeignKey("dashboards.id", ondelete="CASCADE"),
                          nullable=False, index=True)
    title = Column(String(120), nullable=False)
    type = Column(String(12), nullable=False)    # table tile line area bar pie gauge topn map alarms
    x = Column(Integer, nullable=False, default=0)
    y = Column(Integer, nullable=False, default=0)
    w = Column(Integer, nullable=False, default=4)
    h = Column(Integer, nullable=False, default=3)
    config = Column(JSONB, nullable=False, default=dict, server_default="{}")

    dashboard = relationship("Dashboard", back_populates="widgets")


class KpiDefinition(Base):
    """A measured quantity with a target and Green/Amber/Red zones.

    `targets` holds period-bound overrides, newest wins:
    [{"start": "2026-04-01", "end": "2027-03-31", "target": 99.9, "amber": 99.5, "red": 99.0}]
    """
    __tablename__ = "kpi_definitions"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    source = Column(String(16), nullable=False)          # metric | availability | alarms | devices
    metric_name = Column(String(100), nullable=True)
    aggregation = Column(String(8), nullable=False, default="avg")   # avg max min p95 sum last count
    scope = Column(JSONB, nullable=False, default=dict, server_default="{}")
    period = Column(String(8), nullable=False, default="day")        # day week month quarter year
    direction = Column(String(8), nullable=False, default="higher")  # higher | lower (is better)
    unit = Column(String(16), nullable=True)
    target = Column(Float, nullable=False)
    amber = Column(Float, nullable=False)
    red = Column(Float, nullable=False)
    targets = Column(JSONB, nullable=False, default=list, server_default="[]")
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

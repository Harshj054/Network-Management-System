"""Statistical (sigma) thresholds (Task 4.2, RFP #7)."""
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Index, Integer,
    SmallInteger, String, Text, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class BaselineProfile(Base):
    __tablename__ = "baseline_profiles"
    __table_args__ = (
        CheckConstraint("scope_type IN ('all','critical','group','branch','device')",
                        name="ck_baseline_scope"),
        CheckConstraint("(scope_type IN ('all','critical')) = (scope_id IS NULL)",
                        name="ck_baseline_scope_id"),
        CheckConstraint("method IN ('hour_of_week','rolling')", name="ck_baseline_method"),
        CheckConstraint("resolution IN ('5m','1h')", name="ck_baseline_resolution"),
        CheckConstraint("polarity IN ('rising','falling','both')", name="ck_baseline_polarity"),
        CheckConstraint("sigma_set > 0 AND sigma_reset >= 0 AND sigma_reset <= sigma_set",
                        name="ck_baseline_sigma"),
        CheckConstraint("lookback_days BETWEEN 1 AND 90", name="ck_baseline_lookback"),
        CheckConstraint("evaluate_every_s BETWEEN 60 AND 86400", name="ck_baseline_every"),
        CheckConstraint("severity IN ('critical','major','minor','warning')",
                        name="ck_baseline_severity"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    metric_name = Column(String(100), nullable=False)
    scope_type = Column(String(10), nullable=False, default="all", server_default="all")
    scope_id = Column(Integer, nullable=True)
    target_pattern = Column(String(200), nullable=True)      # interface / mount name filter
    method = Column(String(14), nullable=False, default="hour_of_week",
                    server_default="hour_of_week")
    resolution = Column(String(3), nullable=False, default="1h", server_default="1h")
    lookback_days = Column(SmallInteger, nullable=False, default=14, server_default="14")
    evaluate_every_s = Column(Integer, nullable=False, default=300, server_default="300")
    polarity = Column(String(8), nullable=False, default="rising", server_default="rising")
    sigma_set = Column(Float, nullable=False, default=3.0, server_default="3")
    sigma_reset = Column(Float, nullable=False, default=2.0, server_default="2")
    min_samples = Column(Integer, nullable=False, default=6, server_default="6")
    min_stddev = Column(Float, nullable=False, default=0.0, server_default="0")
    severity = Column(String(10), nullable=False, default="warning", server_default="warning")
    last_computed_at = Column(DateTime(timezone=True), nullable=True)
    last_evaluated_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow,
                        nullable=False)


class MetricBaseline(Base):
    """mean and σ of one object's metric for one slot (hour of week 0–167, or -1 rolling)."""
    __tablename__ = "metric_baselines"
    __table_args__ = (
        UniqueConstraint("profile_id", "device_id", "label_hash", "slot",
                         name="uq_metric_baseline"),
        Index("ix_metric_baselines_lookup", "profile_id", "device_id", "label_hash"),
    )

    id = Column(BigInteger, primary_key=True)
    profile_id = Column(Integer, ForeignKey("baseline_profiles.id", ondelete="CASCADE"),
                        nullable=False)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    metric_name = Column(String(100), nullable=False)
    label_hash = Column(String(16), nullable=False, default="", server_default="")
    labels = Column(JSONB, nullable=False, default=dict, server_default="{}")
    slot = Column(SmallInteger, nullable=False)
    mean = Column(Float, nullable=False)
    stddev = Column(Float, nullable=False)
    samples = Column(Integer, nullable=False)
    computed_at = Column(DateTime(timezone=True), nullable=False, default=_utcnow)

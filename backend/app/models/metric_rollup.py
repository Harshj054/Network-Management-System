"""Summary tiers of `metrics` (RFP #23). Written only by rollup_worker.py.

No foreign key to devices, the same as `metrics`: app.core.metric_purge
removes a deleted device's rows from here too.
"""
from sqlalchemy import Column, DateTime, Float, Integer, String
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


class _RollupColumns:
    bucket = Column(DateTime(timezone=True), primary_key=True)
    device_id = Column(Integer, primary_key=True)
    metric_name = Column(String(100), primary_key=True)
    label_hash = Column(String(16), primary_key=True, default="", server_default="")
    labels = Column(JSONB, nullable=False, server_default="{}", default=dict)
    samples = Column(Integer, nullable=False)
    avg = Column(Float, nullable=False)
    min = Column(Float, nullable=False)
    max = Column(Float, nullable=False)
    last = Column(Float, nullable=False)
    last_at = Column(DateTime(timezone=True), nullable=False)


class MetricRollup5m(_RollupColumns, Base):
    __tablename__ = "metric_rollups_5m"


class MetricRollup1h(_RollupColumns, Base):
    __tablename__ = "metric_rollups_1h"


class MetricRollup1d(_RollupColumns, Base):
    __tablename__ = "metric_rollups_1d"


class MetricRollupState(Base):
    """How far each tier has been rolled up. `done_until` is exclusive and
    always on a bucket boundary of its tier."""
    __tablename__ = "metric_rollup_state"

    tier = Column(String(8), primary_key=True)
    done_until = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=True)

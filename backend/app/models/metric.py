from sqlalchemy import Column, DateTime, Float, Integer, String
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


class Metric(Base):
    __tablename__ = "metrics"

    timestamp = Column(DateTime(timezone=True), primary_key=True)
    # Deliberately no foreign key to devices: a cascade made deleting devices
    # take minutes. app.core.metric_purge removes a deleted device's samples.
    device_id = Column(Integer, primary_key=True)
    metric_name = Column(String(100), primary_key=True)
    label_hash = Column(String(16), primary_key=True, default="", server_default="")
    metric_value = Column(Float, nullable=False)
    labels = Column(JSONB, nullable=False, server_default="{}", default=dict)

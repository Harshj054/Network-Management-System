from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from app.core.database import Base


class Device(Base):
    __tablename__ = "devices"

    id = Column(Integer, primary_key=True, index=True)
    ip_address = Column(String(45), unique=True, nullable=False, index=True)
    hostname = Column(String(255), nullable=True)
    # What an administrator chose to call it. A separate column so that the
    # hostname stays what the device reports, and the poller can never undo it.
    display_name = Column(String(255), nullable=True)
    vendor = Column(String(100), nullable=True)
    model = Column(String(100), nullable=True)
    location = Column(String(255), nullable=True)
    status = Column(String(20), nullable=False, default="unknown")
    snmp_status = Column(String(10), nullable=False, default="unknown", server_default="unknown")
    os_info = Column(String(255), nullable=True)
    # Free string like status/snmp_status; the allowed set lives in Pydantic.
    # NULL means untagged, which is distinct from an explicit "other".
    device_type = Column(String(32), nullable=True)
    # Vendor-reported facts that have no column of their own: a FortiGate's
    # serial and firmware build, a printer's page count, and whatever the
    # next vendor module decides to record. Sparse on purpose -- a device
    # carries only the keys its agent actually answered.
    attributes = Column(JSONB, nullable=False, default=dict, server_default="{}")
    # When the current `status` began. Denormalised from
    # device_state_changes so the inventory list can show "down 6h" without
    # joining the transition history for every row.
    state_since = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    credentials = relationship("Credential", secondary="device_credentials", lazy="selectin")

    @property
    def label(self) -> str:
        return (
            (self.display_name or "").strip()
            or (self.hostname or "").strip()
            or self.ip_address
        )

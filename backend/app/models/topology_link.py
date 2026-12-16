from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, Integer, SmallInteger, String
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


class TopologyLink(Base):
    __tablename__ = "topology_links"

    id = Column(Integer, primary_key=True, index=True)
    source_device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    target_device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    source_interface = Column(String(100), nullable=True)
    target_interface = Column(String(100), nullable=True)
    link_type = Column(String(20), nullable=False, default="manual")
    # Task 6.2. For discovered links: the strongest protocol that found the
    # pair (lldp, cdp, fdp, sonmp, fdb, arp, gateway, inferred), how sure we
    # are (0-100), every protocol that saw it, and when it was first and last
    # seen. A discovered link not seen within the age-out window is removed.
    protocol = Column(String(12), nullable=True)
    confidence = Column(SmallInteger, nullable=True)
    evidence = Column(JSONB, nullable=False, default=dict, server_default="{}")
    first_seen_at = Column(DateTime(timezone=True), nullable=True,
                           default=lambda: datetime.now(timezone.utc))
    last_seen_at = Column(DateTime(timezone=True), nullable=True,
                          default=lambda: datetime.now(timezone.utc))

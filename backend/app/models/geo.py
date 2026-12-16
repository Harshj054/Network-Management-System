"""Sites and inter-site links for the Geo topology view (Task 7.2, RFP #28)."""
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint, Column, DateTime, Float, ForeignKey, Integer, String, Text,
    UniqueConstraint,
)

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class Site(Base):
    __tablename__ = "sites"
    __table_args__ = (
        CheckConstraint("latitude IS NULL OR (latitude BETWEEN -90 AND 90)", name="ck_site_lat"),
        CheckConstraint("longitude IS NULL OR (longitude BETWEEN -180 AND 180)", name="ck_site_lon"),
    )

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    code = Column(String(32), nullable=True)
    address = Column(String(255), nullable=True)
    description = Column(Text, nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)


class SiteLink(Base):
    """A WAN or other link a person draws between two sites.

    Links between devices at different sites are derived from topology_links
    at read time and are not stored here.
    """

    __tablename__ = "site_links"
    __table_args__ = (
        UniqueConstraint("site_a_id", "site_b_id", name="uq_site_link_pair"),
        CheckConstraint("site_a_id < site_b_id", name="ck_site_link_order"),
    )

    id = Column(Integer, primary_key=True)
    site_a_id = Column(Integer, ForeignKey("sites.id", ondelete="CASCADE"), nullable=False)
    site_b_id = Column(Integer, ForeignKey("sites.id", ondelete="CASCADE"), nullable=False)
    label = Column(String(120), nullable=True)
    kind = Column(String(16), nullable=False, default="wan", server_default="wan")
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)

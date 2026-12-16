"""Discovery inputs, detected services and learned L2/L3 topology (Phase 6).

Custom field *values* live in ``devices.attributes["custom"]``; this module
only holds their definitions. Everything else here is written by discovery
(``discovery_probes.py``, ``topology_discovery.py``) and read by the UI.
"""
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, Column, DateTime, ForeignKey, Integer, SmallInteger, String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class CustomFieldDefinition(Base):
    """A user-defined inventory column (Task 6.1, RFP #1).

    ``key`` is the stable name under ``devices.attributes["custom"]``;
    ``label`` is what people see and may be renamed freely. ``csv_aliases``
    are extra CSV header spellings that map onto this field on import.
    """

    __tablename__ = "custom_field_definitions"

    id = Column(Integer, primary_key=True)
    key = Column(String(48), nullable=False, unique=True)
    label = Column(String(80), nullable=False)
    field_type = Column(String(12), nullable=False, default="text", server_default="text")
    choices = Column(JSONB, nullable=False, default=list, server_default="[]")
    csv_aliases = Column(JSONB, nullable=False, default=list, server_default="[]")
    show_in_inventory = Column(Boolean, nullable=False, default=True, server_default="true")
    sort_order = Column(Integer, nullable=False, default=100, server_default="100")
    created_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)


class DeviceService(Base):
    """A protocol or service found listening on a device (Task 6.1, RFP #4)."""

    __tablename__ = "device_services"
    __table_args__ = (
        UniqueConstraint("device_id", "service", "port", name="uq_device_service_port"),
    )

    id = Column(Integer, primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"),
                       nullable=False, index=True)
    service = Column(String(24), nullable=False, index=True)
    port = Column(Integer, nullable=False)
    transport = Column(String(4), nullable=False, default="tcp", server_default="tcp")
    banner = Column(String(255), nullable=True)
    detail = Column(JSONB, nullable=False, default=dict, server_default="{}")
    first_seen_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    last_seen_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)


class Subnet(Base):
    """A subnet learned from interface addresses or routes (Task 6.2, RFP #29)."""

    __tablename__ = "subnets"

    id = Column(Integer, primary_key=True)
    cidr = Column(String(43), nullable=False, unique=True)
    name = Column(String(120), nullable=True)
    # connected (an interface address on a polled device), route, or manual.
    source = Column(String(12), nullable=False, default="connected", server_default="connected")
    gateway_ip = Column(String(45), nullable=True)
    vlan = Column(Integer, nullable=True)
    learned_from_device_id = Column(Integer, ForeignKey("devices.id", ondelete="SET NULL"),
                                    nullable=True)
    first_seen_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)
    last_seen_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)


class MacForwardingEntry(Base):
    """One row of a switch's forwarding table, joined with ARP for the IP."""

    __tablename__ = "mac_forwarding_entries"
    __table_args__ = (
        UniqueConstraint("device_id", "mac", "vlan", name="uq_fdb_device_mac_vlan"),
    )

    id = Column(Integer, primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"),
                       nullable=False, index=True)
    mac = Column(String(17), nullable=False, index=True)
    vlan = Column(Integer, nullable=False, default=0, server_default="0")
    port = Column(String(100), nullable=True)
    if_index = Column(Integer, nullable=True)
    ip_address = Column(String(45), nullable=True, index=True)
    # Devices whose own address answers to this MAC, when known.
    matched_device_id = Column(Integer, ForeignKey("devices.id", ondelete="SET NULL"),
                               nullable=True)
    port_mac_count = Column(Integer, nullable=True)
    last_seen_at = Column(DateTime(timezone=True), default=_utcnow, nullable=False)


class TopologySettings(Base):
    """Singleton (id=1): the discovery schedule and map display settings."""

    __tablename__ = "topology_settings"

    id = Column(SmallInteger, primary_key=True, default=1)
    enabled = Column(Boolean, nullable=False, default=False, server_default="false")
    interval_minutes = Column(Integer, nullable=False, default=60, server_default="60")
    age_out_hours = Column(Integer, nullable=False, default=72, server_default="72")
    min_confidence = Column(Integer, nullable=False, default=0, server_default="0")
    # Geo view (Task 7.2): "none" draws no tiles (works offline), "local"
    # serves storage/tiles/{z}/{x}/{y}.png, "url" uses geo_tile_url.
    geo_tile_mode = Column(String(8), nullable=False, default="none", server_default="none")
    geo_tile_url = Column(String(500), nullable=True)
    geo_attribution = Column(String(200), nullable=True)
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    last_result = Column(JSONB, nullable=False, default=dict, server_default="{}")
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)
    updated_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

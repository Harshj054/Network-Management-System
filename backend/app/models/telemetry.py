"""Phase 8 telemetry: WAN QoS probes (Task 8.1), CBQoS trees (Task 8.2) and
the physical inventory with lifecycle dates (Task 8.4).

Measurements themselves are ordinary labelled `metrics` rows; these tables
hold only what a chart cannot: which probes and policies exist, and the
parent/child shape of a nested QoS policy.
"""
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean, Column, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


def _now():
    return datetime.now(timezone.utc)


class QosProbe(Base):
    """One measurement operation: a vendor probe found on a device, or the
    NMS's own ICMP probe towards it."""
    __tablename__ = "qos_probes"
    __table_args__ = (UniqueConstraint("device_id", "source", "probe_key", name="uq_qos_probe"),)

    id = Column(Integer, primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True)
    source = Column(String(8), nullable=False)          # ipsla | rpm | nqa | nms
    probe_key = Column(String(160), nullable=False)     # vendor index, e.g. "12" or "owner/test"
    name = Column(String(160), nullable=True)           # tag / test name
    op_type = Column(String(16), nullable=False, default="other")  # icmp udp-jitter http tcp dns ftp other
    target = Column(String(255), nullable=True)
    last_ok = Column(Boolean, nullable=True)
    last_values = Column(JSONB, nullable=False, default=dict, server_default="{}")
    first_seen = Column(DateTime(timezone=True), nullable=False, default=_now)
    last_seen = Column(DateTime(timezone=True), nullable=False, default=_now)


class CbqosObject(Base):
    """One node of a device's class-based QoS tree: service policy, class,
    or an action under a class. Child policies hang off their parent class,
    which is how nested (hierarchical) policies appear."""
    __tablename__ = "cbqos_objects"
    __table_args__ = (UniqueConstraint("device_id", "policy_index", "object_index",
                                       name="uq_cbqos_object"),)

    id = Column(Integer, primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True)
    policy_index = Column(Integer, nullable=False)
    object_index = Column(Integer, nullable=False)
    parent_index = Column(Integer, nullable=True)
    object_type = Column(String(16), nullable=False)    # policymap classmap match queueing red shaping police set other
    name = Column(String(160), nullable=True)
    config_index = Column(Integer, nullable=True)
    if_index = Column(Integer, nullable=True)
    interface = Column(String(160), nullable=True)
    direction = Column(String(8), nullable=True)        # input | output
    detail = Column(JSONB, nullable=False, default=dict, server_default="{}")
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now)


class HardwareComponent(Base):
    """An ENTITY-MIB physical entity: chassis, module, PSU, fan, port..."""
    __tablename__ = "hardware_components"
    __table_args__ = (UniqueConstraint("device_id", "ent_index", name="uq_hw_component"),)

    id = Column(Integer, primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True)
    ent_index = Column(Integer, nullable=False)
    parent_index = Column(Integer, nullable=True)
    position = Column(Integer, nullable=True)
    ent_class = Column(String(16), nullable=False, default="other")
    name = Column(String(255), nullable=True)
    description = Column(String(255), nullable=True)
    model = Column(String(100), nullable=True, index=True)
    serial = Column(String(100), nullable=True)
    hw_rev = Column(String(64), nullable=True)
    fw_rev = Column(String(64), nullable=True)
    sw_rev = Column(String(100), nullable=True)
    manufacturer = Column(String(100), nullable=True)
    is_fru = Column(Boolean, nullable=True)
    first_seen = Column(DateTime(timezone=True), nullable=False, default=_now)
    last_seen = Column(DateTime(timezone=True), nullable=False, default=_now)


class LifecycleRecord(Base):
    """Vendor end-of-life dates for one product ID (or a PID prefix)."""
    __tablename__ = "lifecycle_records"
    __table_args__ = (UniqueConstraint("product_id", "match_type", name="uq_lifecycle_pid"),)

    id = Column(Integer, primary_key=True)
    vendor = Column(String(100), nullable=True)
    product_id = Column(String(100), nullable=False)    # stored upper-case
    match_type = Column(String(8), nullable=False, default="exact")   # exact | prefix
    description = Column(String(255), nullable=True)
    announced = Column(Date, nullable=True)
    end_of_sale = Column(Date, nullable=True)
    end_of_sw_maintenance = Column(Date, nullable=True)
    end_of_security = Column(Date, nullable=True)
    last_day_of_support = Column(Date, nullable=True)
    replacement = Column(String(100), nullable=True)
    url = Column(String(500), nullable=True)
    source = Column(String(12), nullable=False, default="csv")   # csv | manual | cisco_eox
    notes = Column(Text, nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)

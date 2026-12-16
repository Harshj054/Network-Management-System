"""Task 8.3: hypervisor connections and the cluster -> host -> VM tree."""
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


def _now():
    return datetime.now(timezone.utc)


class VirtConnection(Base):
    """Where to read one virtual estate from, and with which credential."""
    __tablename__ = "virt_connections"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False, unique=True)
    platform = Column(String(12), nullable=False)       # vmware | nutanix | xen | kvm | proxmox | hyperv
    address = Column(String(255), nullable=False)
    port = Column(Integer, nullable=True)
    credential_id = Column(Integer, ForeignKey("credentials.id", ondelete="RESTRICT"), nullable=False)
    verify_tls = Column(Boolean, nullable=False, default=True, server_default="true")
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    interval_seconds = Column(Integer, nullable=False, default=300, server_default="300")
    # Per-platform options, validated by the API: Hyper-V's {"jea_endpoint": ...}.
    options = Column(JSONB, nullable=False, default=dict, server_default="{}")
    last_poll_at = Column(DateTime(timezone=True), nullable=True)
    last_ok = Column(Boolean, nullable=True)
    last_error = Column(Text, nullable=True)
    counts = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)


class Cluster(Base):
    __tablename__ = "virt_clusters"
    __table_args__ = (UniqueConstraint("connection_id", "external_id", name="uq_virt_cluster"),)

    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("virt_connections.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    external_id = Column(String(160), nullable=False)
    name = Column(String(255), nullable=False)
    # Rollups, recomputed after every poll from the hosts and VMs below.
    rollup = Column(JSONB, nullable=False, default=dict, server_default="{}")
    last_seen = Column(DateTime(timezone=True), nullable=False, default=_now)


class HypervisorHost(Base):
    __tablename__ = "virt_hosts"
    __table_args__ = (UniqueConstraint("connection_id", "external_id", name="uq_virt_host"),)

    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("virt_connections.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    cluster_id = Column(Integer, ForeignKey("virt_clusters.id", ondelete="SET NULL"), nullable=True, index=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="SET NULL"), nullable=True, index=True)
    external_id = Column(String(160), nullable=False)
    name = Column(String(255), nullable=False)
    address = Column(String(64), nullable=True)
    state = Column(String(24), nullable=True)           # connected | disconnected | maintenance | ...
    power_state = Column(String(16), nullable=True)
    version = Column(String(160), nullable=True)
    cpu_cores = Column(Integer, nullable=True)
    cpu_mhz = Column(Float, nullable=True)
    cpu_pct = Column(Float, nullable=True)
    memory_bytes = Column(BigInteger, nullable=True)
    memory_pct = Column(Float, nullable=True)
    detail = Column(JSONB, nullable=False, default=dict, server_default="{}")
    last_seen = Column(DateTime(timezone=True), nullable=False, default=_now)


class VirtualMachine(Base):
    __tablename__ = "virt_vms"
    __table_args__ = (UniqueConstraint("connection_id", "external_id", name="uq_virt_vm"),)

    id = Column(Integer, primary_key=True)
    connection_id = Column(Integer, ForeignKey("virt_connections.id", ondelete="CASCADE"),
                           nullable=False, index=True)
    host_id = Column(Integer, ForeignKey("virt_hosts.id", ondelete="SET NULL"), nullable=True, index=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="SET NULL"), nullable=True, index=True)
    external_id = Column(String(160), nullable=False)
    name = Column(String(255), nullable=False)
    power_state = Column(String(16), nullable=True)     # on | off | suspended | unknown
    guest_os = Column(String(160), nullable=True)
    ip_addresses = Column(JSONB, nullable=False, default=list, server_default="[]")
    vcpus = Column(Integer, nullable=True)
    memory_bytes = Column(BigInteger, nullable=True)
    disk_bytes = Column(BigInteger, nullable=True)
    cpu_pct = Column(Float, nullable=True)
    memory_pct = Column(Float, nullable=True)
    detail = Column(JSONB, nullable=False, default=dict, server_default="{}")
    last_seen = Column(DateTime(timezone=True), nullable=False, default=_now)

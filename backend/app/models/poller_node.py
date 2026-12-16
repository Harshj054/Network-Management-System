"""Phase 10: remote/regional pollers (Task 10.1) and OT edges (Task 10.2).

The central poller is not a row: a NULL node id means "central" wherever a
node is referenced (assignments resolve to it, poller_runs.node_id NULL is
its observation window).
"""
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base


def _now():
    return datetime.now(timezone.utc)


NODE_ROLES = ("regional", "remote", "ot_edge")
AUTH_MODES = ("token", "mtls", "both")
FAILOVER_MODES = ("parent", "node", "none")
SCOPE_TYPES = ("device", "subnet", "group")


class PollerNode(Base):
    __tablename__ = "poller_nodes"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False, unique=True)
    role = Column(String(12), nullable=False, default="remote")
    parent_id = Column(Integer, ForeignKey("poller_nodes.id", ondelete="SET NULL"), nullable=True)
    description = Column(Text, nullable=True)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    auth_mode = Column(String(8), nullable=False, default="token", server_default="token")
    token_hash = Column(String(64), nullable=True, unique=True)
    token_prefix = Column(String(16), nullable=True)
    cert_cn = Column(String(255), nullable=True)
    failover_mode = Column(String(8), nullable=False, default="parent", server_default="parent")
    failover_node_id = Column(Integer, ForeignKey("poller_nodes.id", ondelete="SET NULL"),
                              nullable=True)
    failover_after_seconds = Column(Integer, nullable=False, default=120, server_default="120")
    # Per-node lock: the instance currently holding the node, and until when.
    instance_id = Column(String(64), nullable=True)
    lease_expires_at = Column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at = Column(DateTime(timezone=True), nullable=True)
    last_batch_at = Column(DateTime(timezone=True), nullable=True)
    last_address = Column(String(64), nullable=True)
    version = Column(String(32), nullable=True)
    stats = Column(JSONB, nullable=False, default=dict, server_default="{}")
    config_version = Column(Integer, nullable=False, default=1, server_default="1")
    # OT edge (Task 10.2).
    ot_transport = Column(String(8), nullable=True)            # udp | file
    ot_key_enc = Column(Text, nullable=True)
    ot_bundle_serial = Column(Integer, nullable=False, default=0, server_default="0")
    ot_state = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)


class PollerAssignment(Base):
    __tablename__ = "poller_assignments"
    __table_args__ = (UniqueConstraint("scope_type", "scope_value", name="uq_poller_assignment_scope"),)

    id = Column(Integer, primary_key=True)
    node_id = Column(Integer, ForeignKey("poller_nodes.id", ondelete="CASCADE"), nullable=False,
                     index=True)
    scope_type = Column(String(8), nullable=False)
    scope_value = Column(String(64), nullable=False)
    priority = Column(Integer, nullable=False, default=100, server_default="100")
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)


class CollectBatch(Base):
    """A batch of results from a remote poller or OT edge, waiting for the poller."""
    __tablename__ = "collect_batches"
    __table_args__ = (
        UniqueConstraint("node_id", "batch_id", name="uq_collect_batch"),
        Index("ix_collect_batches_pending", "id", postgresql_where=text("processed_at IS NULL")),
    )

    id = Column(BigInteger, primary_key=True)
    node_id = Column(Integer, ForeignKey("poller_nodes.id", ondelete="CASCADE"), nullable=False)
    batch_id = Column(String(64), nullable=False)
    via = Column(String(255), nullable=True)
    source = Column(String(8), nullable=False, default="https", server_default="https")
    received_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    item_count = Column(Integer, nullable=False, default=0, server_default="0")
    payload = Column(JSONB, nullable=True)
    processed_at = Column(DateTime(timezone=True), nullable=True)
    rejected = Column(Integer, nullable=False, default=0, server_default="0")
    error = Column(Text, nullable=True)


class OtStreamGap(Base):
    """A sequence range an OT edge sent that never arrived (and FEC could not rebuild)."""
    __tablename__ = "ot_stream_gaps"

    id = Column(BigInteger, primary_key=True)
    node_id = Column(Integer, ForeignKey("poller_nodes.id", ondelete="CASCADE"), nullable=False,
                     index=True)
    epoch = Column(String(64), nullable=False)
    from_seq = Column(BigInteger, nullable=False)
    to_seq = Column(BigInteger, nullable=False)
    from_at = Column(DateTime(timezone=True), nullable=True)
    to_at = Column(DateTime(timezone=True), nullable=True)
    detected_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    recovered = Column(Boolean, nullable=False, default=False, server_default="false")
    packets = Column(Integer, nullable=False, default=0, server_default="0")

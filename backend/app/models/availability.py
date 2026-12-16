from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Column, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint,
)

from app.core.database import Base


class DeviceStateChange(Base):
    """One row per reachability transition, never one per poll.

    `previous_duration_seconds` is written at transition time rather than
    derived on read: deriving it needs the neighbouring row, which turns
    every availability query into a window function over the device's whole
    history. Written once, read many.
    """

    __tablename__ = "device_state_changes"

    id = Column(BigInteger, primary_key=True)
    device_id = Column(Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False)
    state = Column(String(10), nullable=False)          # up | down | unknown
    previous_state = Column(String(10), nullable=True)  # NULL on first sight
    changed_at = Column(DateTime(timezone=True), nullable=False,
                        default=lambda: datetime.now(timezone.utc))
    previous_duration_seconds = Column(Float, nullable=True)
    source = Column(String(10), nullable=False, default="ping")


class PollerRun(Base):
    """A window during which the poller was actually watching.

    Without this a poller restart reads as every device going down at once,
    and the availability figures are wrong in a way no reader could detect.
    The gaps between consecutive runs are the periods we cannot speak for.
    """

    __tablename__ = "poller_runs"
    __table_args__ = (UniqueConstraint("node_id", "run_key", name="uq_poller_runs_node_key"),)

    id = Column(Integer, primary_key=True)
    pid = Column(Integer, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=False,
                        default=lambda: datetime.now(timezone.utc))
    last_seen_at = Column(DateTime(timezone=True), nullable=False,
                          default=lambda: datetime.now(timezone.utc))
    cycles = Column(Integer, nullable=False, default=0)
    # Phase 10: which poller watched (NULL = central) and the node's own key
    # for the run, so windows a remote poller reports late are merged, not doubled.
    node_id = Column(Integer, ForeignKey("poller_nodes.id", ondelete="CASCADE"), nullable=True)
    run_key = Column(String(64), nullable=True)

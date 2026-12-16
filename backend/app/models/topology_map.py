from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from app.core.database import Base


def _utcnow():
    return datetime.now(timezone.utc)


class TopologyMap(Base):
    """A hand-built network map.

    Distinct from the auto-discovered graph in `topology_links`: discovery
    never reads or writes these tables, and nothing here appears in
    GET /topology/links.

    v1 ships a single map (lazily created as "Default") and exposes no map
    switcher, but the parent row exists so adding one later is a UI change
    rather than a migration of live node/edge rows.
    """

    __tablename__ = "topology_maps"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    # Task 7.1: several maps, a switcher, and a canvas background.
    description = Column(Text, nullable=True)
    background = Column(JSONB, nullable=False, default=dict, server_default="{}")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    nodes = relationship(
        "TopologyMapNode",
        back_populates="map",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    edges = relationship(
        "TopologyMapEdge",
        back_populates="map",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    shapes = relationship(
        "TopologyMapShape",
        back_populates="map",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="TopologyMapShape.z",
    )


class TopologyMapNode(Base):
    """One device placed on a map, at a position the user chose."""

    __tablename__ = "topology_map_nodes"
    __table_args__ = (
        UniqueConstraint("map_id", "device_id", name="uq_map_node_device"),
    )

    id = Column(Integer, primary_key=True, index=True)
    map_id = Column(
        Integer,
        ForeignKey("topology_maps.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    device_id = Column(
        Integer, ForeignKey("devices.id", ondelete="CASCADE"), nullable=False
    )
    x = Column(Float, nullable=False)
    y = Column(Float, nullable=False)
    created_at = Column(DateTime(timezone=True), default=_utcnow)

    map = relationship("TopologyMap", back_populates="nodes")
    device = relationship("Device", lazy="selectin")


class TopologyMapEdge(Base):
    """A link the user drew between two placed nodes.

    Deliberately references node ids rather than device ids. That is what
    keeps designed links structurally incapable of leaking into the
    discovered view, and it makes removing a node cascade away its links.
    """

    __tablename__ = "topology_map_edges"
    __table_args__ = (
        UniqueConstraint(
            "map_id", "source_node_id", "target_node_id", name="uq_map_edge_pair"
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    map_id = Column(
        Integer,
        ForeignKey("topology_maps.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source_node_id = Column(
        Integer,
        ForeignKey("topology_map_nodes.id", ondelete="CASCADE"),
        nullable=False,
    )
    target_node_id = Column(
        Integer,
        ForeignKey("topology_map_nodes.id", ondelete="CASCADE"),
        nullable=False,
    )
    # React Flow handle ids. Nullable because the existing DeviceNode leaves
    # its Top/Bottom handles without ids.
    source_handle = Column(String(8), nullable=True)
    target_handle = Column(String(8), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)

    map = relationship("TopologyMap", back_populates="edges")


class TopologyMapShape(Base):
    """A free drawing element on a map (Task 7.1, RFP #31/#32).

    kind: rect, ellipse, cloud, zone, text, line, arrow, image, stencil.
    Lines and arrows use ``points`` ([[x, y], ...], absolute); everything
    else is the box x/y/w/h. ``style`` holds fill, stroke, stroke_width,
    dash, opacity, font_size, color, align. Images reference a map asset;
    stencils name a built-in vendor stencil.
    """

    __tablename__ = "topology_map_shapes"

    id = Column(Integer, primary_key=True)
    map_id = Column(Integer, ForeignKey("topology_maps.id", ondelete="CASCADE"),
                    nullable=False, index=True)
    kind = Column(String(12), nullable=False)
    x = Column(Float, nullable=False, default=0)
    y = Column(Float, nullable=False, default=0)
    w = Column(Float, nullable=False, default=120)
    h = Column(Float, nullable=False, default=80)
    rotation = Column(Float, nullable=False, default=0, server_default="0")
    z = Column(Integer, nullable=False, default=0, server_default="0")
    text = Column(String(2000), nullable=True)
    style = Column(JSONB, nullable=False, default=dict, server_default="{}")
    points = Column(JSONB, nullable=True)
    asset_id = Column(Integer, ForeignKey("map_assets.id", ondelete="SET NULL"), nullable=True)
    stencil = Column(String(48), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)
    updated_at = Column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    map = relationship("TopologyMap", back_populates="shapes")


class MapAsset(Base):
    """An uploaded image, validated and re-encoded, under storage/map_assets/."""

    __tablename__ = "map_assets"

    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    filename = Column(String(80), nullable=False, unique=True)
    content_type = Column(String(32), nullable=False)
    size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    uploaded_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow)

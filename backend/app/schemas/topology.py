from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.core.membership import MAX_SCAN_ADDRESSES
from app.schemas.device import DeviceOut


class LinkCreate(BaseModel):
    source_device_id: int
    target_device_id: int
    source_interface: str | None = None
    target_interface: str | None = None
    link_type: str = "manual"


class LinkOut(BaseModel):
    id: int
    source_device_id: int
    target_device_id: int
    source_interface: str | None = None
    target_interface: str | None = None
    link_type: str
    # Task 6.2
    protocol: str | None = None
    confidence: int | None = None
    evidence: dict = {}
    first_seen_at: datetime | None = None
    last_seen_at: datetime | None = None

    model_config = {"from_attributes": True}


class CsvRow(BaseModel):
    ip: str = Field(..., max_length=64)
    values: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class ScanRequest(BaseModel):
    # The target as typed: "10.0.0.5", "10.0.0.0/24" or "10.0.0.0-10.0.3.255".
    # CSV uploads send `targets` instead: a whole file does not fit here.
    subnet: str | None = Field(None, max_length=2000)
    # One address per uploaded CSV line, already trimmed and deduplicated.
    targets: list[str] | None = Field(None, max_length=MAX_SCAN_ADDRESSES)
    credential_id: int | None = None
    # Which Discovery page method produced the target. None accepts any mix.
    method: Literal["ip", "subnet", "range", "csv"] | None = None
    # When set, every address scanned (responding or not) is pinned to this group.
    group_id: int | None = None
    # Task 6.1: probe live hosts for protocols and services after saving.
    detect_services: bool = False
    # Task 6.1: CSV columns for each address, applied once the scan has saved.
    # values maps a target (standard field or "cf:<key>") to the raw cell.
    csv_rows: list["CsvRow"] | None = Field(None, max_length=MAX_SCAN_ADDRESSES)


class ScanResult(BaseModel):
    ip: str
    status: str
    hostname: str | None = None
    vendor: str | None = None
    model: str | None = None
    detail: str | None = None
    services: list[str] | None = None
    roles: list[str] | None = None


# ── Designed topology (user-built map) ────────────────────────────────────────
# Kept in this module because it is the topology namespace, but deliberately
# separate types from LinkCreate/LinkOut: designed links reference *node* ids,
# not device ids, which is what keeps them out of the discovered graph.


class MapNodePlacement(BaseModel):
    device_id: int
    x: float
    y: float


class MapNodeBulkCreate(BaseModel):
    """One request for the whole subnet drop, however many devices it places."""

    nodes: list[MapNodePlacement]
    # When set, every newly placed node is linked to this parent node.
    parent_node_id: int | None = None


class MapNodePosition(BaseModel):
    id: int
    x: float
    y: float


class MapPositionBatch(BaseModel):
    positions: list[MapNodePosition]


class MapNodeOut(BaseModel):
    id: int
    device_id: int
    x: float
    y: float
    device: DeviceOut

    model_config = {"from_attributes": True}


class MapEdgeCreate(BaseModel):
    source_node_id: int
    target_node_id: int
    source_handle: str | None = None
    target_handle: str | None = None


class MapEdgeOut(BaseModel):
    id: int
    source_node_id: int
    target_node_id: int
    source_handle: str | None = None
    target_handle: str | None = None

    model_config = {"from_attributes": True}


class MapShapeIn(BaseModel):
    """A free drawing element (Task 7.1)."""

    kind: Literal["rect", "ellipse", "cloud", "zone", "text", "line", "arrow", "image", "stencil"]
    x: float = Field(0, ge=-100000, le=100000)
    y: float = Field(0, ge=-100000, le=100000)
    w: float = Field(120, ge=0, le=20000)
    h: float = Field(80, ge=0, le=20000)
    rotation: float = Field(0, ge=-360, le=360)
    z: int = Field(0, ge=-10000, le=10000)
    text: str | None = Field(None, max_length=2000)
    style: dict = Field(default_factory=dict)
    points: list[list[float]] | None = Field(None, max_length=200)
    asset_id: int | None = None
    stencil: str | None = Field(None, max_length=48)


class MapShapeOut(MapShapeIn):
    id: int
    map_id: int
    model_config = {"from_attributes": True}


class MapShapeGeometry(BaseModel):
    id: int
    x: float = Field(..., ge=-100000, le=100000)
    y: float = Field(..., ge=-100000, le=100000)
    w: float | None = Field(None, ge=0, le=20000)
    h: float | None = Field(None, ge=0, le=20000)
    rotation: float | None = Field(None, ge=-360, le=360)
    z: int | None = Field(None, ge=-10000, le=10000)
    points: list[list[float]] | None = Field(None, max_length=200)


class MapShapeGeometryBatch(BaseModel):
    shapes: list[MapShapeGeometry] = Field(..., max_length=2000)


class MapMetaIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str | None = Field(None, max_length=2000)
    background: dict = Field(default_factory=dict)


class MapSummary(BaseModel):
    id: int
    name: str
    description: str | None = None
    node_count: int = 0
    shape_count: int = 0
    updated_at: datetime | None = None


class MapOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    background: dict = {}
    shapes: list[MapShapeOut] = []
    nodes: list[MapNodeOut]
    edges: list[MapEdgeOut]


class MapBulkResult(BaseModel):
    created: list[MapNodeOut]
    skipped_device_ids: list[int]
    edges_created: int


class MapEdgeFanOut(BaseModel):
    """Link several placed devices to one device, in one request."""

    hub_node_id: int
    node_ids: list[int] = Field(min_length=1, max_length=1000)


class MapEdgeFanOutResult(BaseModel):
    created: list[MapEdgeOut]
    # Already linked to the hub; left as they were.
    skipped: int

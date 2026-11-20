from typing import Literal

from pydantic import BaseModel, Field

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

    model_config = {"from_attributes": True}


class ScanRequest(BaseModel):
    # The target as typed: "10.0.0.5", "10.0.0.0/24" or "10.0.0.0-10.0.3.255".
    subnet: str = Field(max_length=2000)
    credential_id: int | None = None
    # Which Discovery page method produced `subnet`. None accepts any mix.
    method: Literal["ip", "subnet", "range"] | None = None


class ScanResult(BaseModel):
    ip: str
    status: str
    hostname: str | None = None
    vendor: str | None = None
    model: str | None = None
    detail: str | None = None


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


class MapOut(BaseModel):
    id: int
    name: str
    nodes: list[MapNodeOut]
    edges: list[MapEdgeOut]


class MapBulkResult(BaseModel):
    created: list[MapNodeOut]
    skipped_device_ids: list[int]
    edges_created: int

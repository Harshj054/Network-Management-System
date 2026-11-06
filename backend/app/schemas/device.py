from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.credential import CredentialOut

# The column is a free String(32), matching the status/snmp_status convention.
# Validation lives here rather than in a DB enum so adding a role stays a
# one-line change with no migration.
DeviceType = Literal[
    "router",
    "switch",
    "access_point",
    "firewall",
    "server",
    "pc",
    "phone",
    "printer",
    "other",
]


class DeviceCreate(BaseModel):
    ip_address: str
    hostname: str | None = None
    vendor: str | None = None
    model: str | None = None
    location: str | None = None
    device_type: DeviceType | None = None
    credential_ids: list[int] = []


class DeviceUpdate(BaseModel):
    ip_address: str | None = None
    hostname: str | None = None
    # Administrators only; enforced in the route. Empty clears it.
    display_name: str | None = Field(None, max_length=255)
    vendor: str | None = None
    model: str | None = None
    location: str | None = None
    status: str | None = None
    device_type: DeviceType | None = None
    credential_ids: list[int] | None = None


class DeviceOut(BaseModel):
    id: int
    ip_address: str
    hostname: str | None = None
    display_name: str | None = None
    vendor: str | None = None
    model: str | None = None
    location: str | None = None
    status: str
    snmp_status: str = "unknown"
    os_info: str | None = None
    device_type: str | None = None
    # Vendor-reported facts with no column of their own, keyed by display
    # label. Written by the poller's vendor modules; empty for an agent that
    # reports nothing beyond the standard MIBs.
    attributes: dict[str, str] = {}
    # When the current reachability state began. For a device that answers
    # SNMP this is *our* observation, not the device's boot time -- the
    # latter comes from hrSystemUptime (sysUpTime where the agent has no
    # Host Resources) and is served by /devices/uptime.
    state_since: datetime | None = None
    created_at: datetime
    updated_at: datetime
    credentials: list[CredentialOut] = []

    model_config = {"from_attributes": True}

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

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
    is_critical: bool | None = None
    is_hidden: bool | None = None
    # Alarm correlation (Task 2.1). None clears it.
    parent_device_id: int | None = None
    credential_ids: list[int] | None = None
    # Task 6.1: {key: value}; a null or empty value clears that field.
    # Keys absent from the dict are left alone.
    custom_fields: dict | None = None
    # Task 7.2. Send null to clear; leave out to keep.
    site_id: int | None = None
    latitude: float | None = Field(None, ge=-90, le=90)
    longitude: float | None = Field(None, ge=-180, le=180)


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
    # User-defined fields (Task 6.1), kept apart from the vendor facts above.
    custom_fields: dict = {}
    site_id: int | None = None
    latitude: float | None = None
    longitude: float | None = None
    serial_number: str | None = None
    zone: str | None = None
    # When the current reachability state began. For a device that answers
    # SNMP this is *our* observation, not the device's boot time -- the
    # latter comes from hrSystemUptime (sysUpTime where the agent has no
    # Host Resources) and is served by /devices/uptime.
    state_since: datetime | None = None
    is_critical: bool = False
    is_hidden: bool = False
    parent_device_id: int | None = None
    created_at: datetime
    updated_at: datetime
    credentials: list[CredentialOut] = []

    model_config = {"from_attributes": True}

    @field_validator("attributes", mode="before")
    @classmethod
    def _vendor_only(cls, v):
        from app.core.custom_fields import vendor_attrs
        return vendor_attrs(v)


class DeviceListItem(BaseModel):
    """One row of the Inventory list: no credentials, no audit attributes."""
    id: int
    ip_address: str
    hostname: str | None = None
    display_name: str | None = None
    vendor: str | None = None
    model: str | None = None
    device_type: str | None = None
    os_info: str | None = None
    status: str | None = None
    snmp_status: str | None = None
    state_since: datetime | None = None
    is_critical: bool = False
    is_hidden: bool = False
    bucket: str
    credential_names: list[str] = []
    uptime: dict | None = None
    # Task 6.1 / 7.2
    custom_fields: dict = {}
    site_id: int | None = None
    # Task 8.4
    serial_number: str | None = None
    zone: str | None = None
    end_of_sale: date | None = None
    last_day_of_support: date | None = None

    @field_validator("custom_fields", mode="before")
    @classmethod
    def _cf(cls, v):
        return v if isinstance(v, dict) else {}


class DeviceCountSummary(BaseModel):
    all: int = 0
    up: int = 0
    down: int = 0
    inactive: int = 0
    critical: int = 0
    hidden: int = 0


class DeviceQueryPage(BaseModel):
    items: list[DeviceListItem]
    total: int
    limit: int
    offset: int
    counts: DeviceCountSummary

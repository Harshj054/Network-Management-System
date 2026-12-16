"""Shapes for the device-estate audit views.

These describe the inventory as it is actually recorded, and nothing more.
Fields the estate has never populated come back as null rather than as a
guess or a placeholder, and the UI renders them blank: a dossier that
invents a vendor is worse than one that admits it does not know.
"""
from datetime import datetime

from pydantic import BaseModel


class DeviceRow(BaseModel):
    """One device in the roster.

    Deliberately flat. The roster is scanned, sorted and filtered, so every
    column here has to be sortable or filterable without opening a dossier.
    """

    id: int
    ip_address: str
    hostname: str | None
    display_name: str | None = None
    vendor: str | None
    model: str | None
    os_info: str | None
    device_type: str | None
    location: str | None
    status: str
    snmp_status: str

    first_seen: datetime | None
    last_changed: datetime | None
    # When the current `status` began, from the recorded state changes.
    # None means no transition has been recorded for this device yet --
    # which is different from "it has never changed".
    state_since: datetime | None = None
    # Last datapoint of any kind. None means never polled, which is not the
    # same as "polled and down" -- `status` carries that.
    last_metric_at: datetime | None

    open_alerts: int = 0
    worst_open_severity: str | None = None
    software_count: int = 0
    link_count: int = 0

    model_config = {"from_attributes": True}


class DeviceRosterPage(BaseModel):
    """An offset page.

    Offset rather than keyset here, unlike the activity trail: the roster is
    bounded by the size of the estate, the user sorts it by arbitrary
    columns, and a total is wanted on screen. None of that is true of a
    trail that only grows.
    """

    devices: list[DeviceRow]
    total: int
    limit: int
    offset: int
    # Total before filters, so the UI can say "72 of 1017" rather than
    # leaving the user unsure whether a filter is active.
    total_unfiltered: int


class RosterFacets(BaseModel):
    """Distinct values actually present, for the filter controls.

    Built from the data rather than from an enum so a vendor that exists in
    the estate but not in our list still appears. `untagged` counts rows
    where the column is NULL.
    """

    vendors: list[dict]
    device_types: list[dict]
    locations: list[dict]
    statuses: list[dict]
    snmp_statuses: list[dict]
    total: int


class Identity(BaseModel):
    id: int
    ip_address: str
    hostname: str | None
    display_name: str | None = None
    vendor: str | None
    model: str | None
    os_info: str | None
    device_type: str | None
    location: str | None
    status: str
    snmp_status: str
    first_seen: datetime | None
    last_changed: datetime | None
    # Count of identity fields that have a value, out of those tracked. Shown
    # as "6 of 8 recorded" -- a statement of what is on file, not a score.
    fields_recorded: int
    fields_tracked: int


class MetricSeries(BaseModel):
    """One metric name collected for a device, within the window.

    `series` is how many distinct label sets carry this name -- 41 for
    `if_in_bytes` on a 41-port switch. `last_value` is only populated when
    there is exactly one series, because with more than one there is no
    single value to report and picking one would misattribute it.
    """

    metric_name: str
    series: int
    last_at: datetime | None
    last_value: float | None


class AlertRow(BaseModel):
    id: int
    severity: str
    message: str
    triggered_at: datetime | None
    resolved_at: datetime | None
    # Hours open, or hours it was open before resolution.
    age_hours: float | None
    # Suppressed alarms are listed (with why) but not counted (decision 20).
    state: str = "active"
    suppressed_by: str | None = None


class MonitoringPosture(BaseModel):
    polled: bool
    last_metric_at: datetime | None
    window_hours: int
    metrics: list[MetricSeries]
    series_total: int

    open_alerts: int
    open_critical: int
    open_warning: int
    resolved_alerts: int
    worst_open_severity: str | None
    oldest_open_hours: float | None
    alerts: list[AlertRow]
    alerts_truncated: bool


class SoftwareEntry(BaseModel):
    software_name: str
    discovered_at: datetime | None


class SoftwareInventory(BaseModel):
    count: int
    last_discovered_at: datetime | None
    entries: list[SoftwareEntry]
    truncated: bool


class Neighbour(BaseModel):
    device_id: int
    ip_address: str
    hostname: str | None
    local_interface: str | None
    remote_interface: str | None
    link_type: str
    # Which end of the stored row this device is. An auditor tracing a cable
    # needs to know which side was recorded as the source.
    direction: str


class TopologyView(BaseModel):
    link_count: int
    neighbours: list[Neighbour]
    truncated: bool


class DeviceDossier(BaseModel):
    identity: Identity
    monitoring: MonitoringPosture
    software: SoftwareInventory
    topology: TopologyView
    # Rows in the activity trail for this device. The trail itself is read
    # through /audit/objects/device/{id}/history; this is only the count, so
    # the dossier can show the section is non-empty before it is opened.
    history_count: int
    # True when the trail started after this device was created, so the
    # history cannot be complete for it. Stated rather than implied.
    history_predates_trail: bool

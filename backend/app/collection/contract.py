"""K2: the collector contract.

A collector gathers one *component* of a device -- its reachability, its
system counters, its interfaces -- and nothing else. The scheduler decides
when each (device, component, targets) job runs; the collector decides how.

Keeping the two apart is what lets an interface be polled every 30 seconds
while the process table of the same device is read every five minutes, and
it is the seam later collectors (IP SLA, CBQoS, hypervisors) plug into
without touching the scheduler.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, runtime_checkable

# Component keys. Stored in polling_policies.component, so renaming one is a
# data migration, not a refactor.
AVAILABILITY = "availability"
SYSTEM = "system"
INTERFACES = "interfaces"
STORAGE = "storage"
PROCESSES = "processes"
VENDOR = "vendor"
INVENTORY = "inventory"
# Phase 8 collectors (Tasks 8.1, 8.2, 8.4).
WAN_QOS = "wan_qos"
CBQOS = "cbqos"
HARDWARE = "hardware"

COMPONENTS = (AVAILABILITY, SYSTEM, INTERFACES, STORAGE, PROCESSES, VENDOR, INVENTORY,
              WAN_QOS, CBQOS, HARDWARE)
# Components whose policies may name a single interface or mount.
TARGETED_COMPONENTS = (INTERFACES, STORAGE)
# The label key each targeted component's rows carry the target under.
TARGET_LABEL = {INTERFACES: "interface", STORAGE: "mount"}


@dataclass(frozen=True)
class DeviceRef:
    """What a collector may know about a device.

    A snapshot taken when the plan was built, never an ORM object: the
    scheduler runs hundreds of collectors concurrently and a lazily-loaded
    attribute touched across an await would need a session nobody holds.
    """
    id: int
    ip: str
    snmp_community: str | None
    status: str = "unknown"
    snmp_status: str = "unknown"
    device_type: str | None = None


@dataclass
class CollectContext:
    device: DeviceRef
    now: datetime
    # None means every target. A set restricts a targeted component to those
    # names; `exclude` removes names that a sibling job at another interval
    # owns, so no interface is written twice.
    targets: frozenset[str] | None = None
    exclude: frozenset[str] = frozenset()
    # Per-device scratch space owned by the collector across runs, such as
    # the ifIndex-to-name map. Lost on poller restart, so it must only ever
    # be a cache.
    state: dict = field(default_factory=dict)

    def wants(self, name: str) -> bool:
        """Whether a target name belongs to this job."""
        if name in self.exclude:
            return False
        return self.targets is None or name in self.targets


@dataclass
class CollectResult:
    # Rows built with snmp_helpers._m(), so label_hash matches history.
    metrics: list[dict] = field(default_factory=list)
    # Non-numeric findings (sysObjectID, vendor attributes, software list).
    extras: dict = field(default_factory=dict)
    reachable: bool | None = None   # availability only
    ttl: int | None = None          # availability only
    snmp_ok: bool | None = None     # system only
    error: str | None = None


@runtime_checkable
class Collector(Protocol):
    name: str
    default_interval: int
    min_interval: int
    max_interval: int
    requires_snmp: bool
    supports_targets: bool

    async def collect(self, ctx: CollectContext) -> CollectResult: ...

# A collector may also define
#     async def apply(self, session, device, result, at) -> None
# to store what it found beyond metric rows (probe lists, QoS trees,
# hardware). The scheduler calls it inside its device-row transaction for
# any component it has no built-in handling for.


REGISTRY: dict[str, Collector] = {}


def register(collector: Collector) -> Collector:
    if collector.name in REGISTRY:
        raise ValueError(f"Collector {collector.name!r} is already registered")
    REGISTRY[collector.name] = collector
    return collector


def get(name: str) -> Collector:
    return REGISTRY[name]

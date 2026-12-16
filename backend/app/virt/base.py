"""The connector contract for virtual estates (Task 8.3).

Like the K2 collector contract, a connector only reads: it turns one
platform's API into the platform-neutral `Inventory` below, and
`app.virt.service` decides what to store. A connector raises
`ConnectorError` with a message safe to show a user (never one carrying a
password or a raw response body).
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


class ConnectorError(RuntimeError):
    """A failure whose message is safe to store and show."""


class AuthError(ConnectorError):
    """The platform refused the credential. Repeated ones pause automatic
    polling (see `app.virt.service.AUTH_BACKOFF`), so a wrong password cannot
    lock a directory account."""


@dataclass
class ClusterInfo:
    external_id: str
    name: str
    detail: dict = field(default_factory=dict)


@dataclass
class HostInfo:
    external_id: str
    name: str
    cluster_external_id: str | None = None
    address: str | None = None
    state: str | None = None
    power_state: str | None = None
    version: str | None = None
    cpu_cores: int | None = None
    cpu_mhz: float | None = None
    cpu_pct: float | None = None
    memory_bytes: int | None = None
    memory_pct: float | None = None
    detail: dict = field(default_factory=dict)


@dataclass
class VmInfo:
    external_id: str
    name: str
    host_external_id: str | None = None
    power_state: str = "unknown"          # on | off | suspended | unknown
    guest_os: str | None = None
    ip_addresses: list[str] = field(default_factory=list)
    vcpus: int | None = None
    memory_bytes: int | None = None
    disk_bytes: int | None = None
    cpu_pct: float | None = None
    memory_pct: float | None = None
    detail: dict = field(default_factory=dict)


@dataclass
class Inventory:
    clusters: list[ClusterInfo] = field(default_factory=list)
    hosts: list[HostInfo] = field(default_factory=list)
    vms: list[VmInfo] = field(default_factory=list)
    error: str | None = None
    # Hosts that are listed but whose VMs could not be read this time (a
    # cluster node that is down or unreachable). Their previously known VMs
    # are kept, marked stale, instead of being deleted as vanished.
    unreachable_hosts: set[str] = field(default_factory=set)

    def counts(self) -> dict:
        return {"clusters": len(self.clusters), "hosts": len(self.hosts), "vms": len(self.vms),
                "vms_on": sum(1 for v in self.vms if v.power_state == "on")}


@dataclass(frozen=True)
class Endpoint:
    """What a connector may know about a connection: no ORM object."""
    address: str
    port: int | None
    username: str | None
    verify_tls: bool = True
    # Per-platform connection options (e.g. Hyper-V's JEA endpoint name).
    options: dict = field(default_factory=dict)


@runtime_checkable
class Connector(Protocol):
    platform: str
    credential_type: str
    default_port: int

    async def collect(self, conn: Endpoint, secret: str) -> Inventory: ...


REGISTRY: dict[str, Connector] = {}


def register(connector: Connector) -> Connector:
    REGISTRY[connector.platform] = connector
    return connector


def power(value) -> str:
    v = str(value or "").strip().lower().replace("powered_", "").replace("powered", "")
    if v in ("on", "running", "poweredon", "active"):
        return "on"
    if v in ("off", "halted", "shutoff", "shut off", "poweredoff", "shutdown", "crashed"):
        return "off"
    if v in ("suspended", "paused", "pmsuspended"):
        return "suspended"
    return "unknown"


def pct(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(max(0.0, min(100.0, f)), 2)


def usable_ip(value) -> str | None:
    """A guest address worth linking to a device: no loopback, link-local
    or unspecified address, and any "/prefix" suffix dropped."""
    raw = str(value or "").split("/")[0].strip()
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return None
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified:
        return None
    return str(ip)


def to_int(v) -> int | None:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


# Connectors always speak HTTPS to real platforms; tests point them at
# plain-HTTP fakes by changing this.
SCHEME = "https"


def base_url(conn: Endpoint, default_port: int) -> str:
    host = conn.address
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"          # IPv6 literal
    port = conn.port or default_port
    return f"{SCHEME}://{host}:{port}"

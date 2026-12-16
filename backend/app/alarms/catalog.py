"""The metrics a threshold can be set on (Task 2.2).

`label_kind` is the label that names the object a value belongs to: an
interface, a mount, a CPU core, or None for the device itself. Only
interfaces and mounts can be targeted by a binding (exact names, decision
12); every object is still evaluated and alarmed on its own.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class CatalogEntry:
    metric: str
    label: str
    unit: str
    label_kind: str | None = None
    polarity_hint: str = "rising"
    # Worked out from a counter at poll time (app/metrics/rates.py).
    live_rate: bool = False
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


CATALOG: dict[str, CatalogEntry] = {e.metric: e for e in (
    CatalogEntry("cpu_utilization", "CPU utilisation", "%"),
    CatalogEntry("memory_utilization", "Memory utilisation", "%"),
    CatalogEntry("cpu_load", "CPU core load", "%", label_kind="core"),
    CatalogEntry("storage_used_pct", "Disk used", "%", label_kind="mount"),
    CatalogEntry("if_in_util_pct", "Interface utilisation in", "%", label_kind="interface",
                 live_rate=True),
    CatalogEntry("if_out_util_pct", "Interface utilisation out", "%", label_kind="interface",
                 live_rate=True),
    CatalogEntry("if_in_bps", "Interface traffic in", "bit/s", label_kind="interface",
                 live_rate=True),
    CatalogEntry("if_out_bps", "Interface traffic out", "bit/s", label_kind="interface",
                 live_rate=True),
    CatalogEntry("if_err_in_rate", "Interface input errors", "err/s", label_kind="interface",
                 live_rate=True),
    CatalogEntry("if_err_out_rate", "Interface output errors", "err/s", label_kind="interface",
                 live_rate=True),
    CatalogEntry("ping_rtt_ms", "Ping round-trip time", "ms",
                 note="Average of the availability check's 3 echoes"),
    CatalogEntry("ping_loss_pct", "Ping packet loss", "%",
                 note="Of the availability check's 3 echoes"),
)}

TARGET_KINDS = ("interface", "mount")


def entry(metric: str) -> CatalogEntry | None:
    return CATALOG.get(metric)

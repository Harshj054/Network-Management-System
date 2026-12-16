"""Interval defaults, floors and ceilings per component.

Kept free of SNMP imports so the API, the resolver and the collectors all
read the same numbers. The floor protects devices from being polled harder
than an agent comfortably answers; the ceiling exists because the dashboard
only shows samples newer than an hour (routes/dashboard.py `_FRESH_MINUTES`)
and availability needs a heartbeat it can trust.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from app.collection.contract import (
    AVAILABILITY, CBQOS, HARDWARE, INTERFACES, INVENTORY, PROCESSES, STORAGE, SYSTEM, VENDOR,
    WAN_QOS,
)


@dataclass(frozen=True)
class Limits:
    default: int
    minimum: int
    maximum: int

    def clamp(self, seconds: int) -> int:
        return max(self.minimum, min(self.maximum, int(seconds)))


_BASE = {
    AVAILABILITY: Limits(30, 10, 300),
    SYSTEM: Limits(30, 30, 3600),
    INTERFACES: Limits(30, 30, 3600),
    STORAGE: Limits(60, 60, 3600),
    PROCESSES: Limits(300, 300, 3600),
    VENDOR: Limits(30, 30, 3600),
    # Hostname, model and OS change rarely; this was every cycle before.
    INVENTORY: Limits(900, 300, 3600),
    # Probe results change once per probe frequency (usually 60 s or more);
    # the NMS-side ICMP probe sends ten echoes, so not more often than 1 min.
    WAN_QOS: Limits(300, 60, 3600),
    CBQOS: Limits(300, 60, 3600),
    # Modules and serials: hourly is plenty, and an ENTITY-MIB walk of a
    # chassis switch is thousands of rows.
    HARDWARE: Limits(3600, 900, 86400),
}

# Components whose built-in default follows POLL_INTERVAL_SECONDS, so an
# existing .env keeps meaning what it meant before policies existed.
_FOLLOWS_GLOBAL_ENV = (AVAILABILITY, SYSTEM, INTERFACES, STORAGE, VENDOR)


def _env_interval() -> int | None:
    raw = os.environ.get("POLL_INTERVAL_SECONDS")
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


def limits_for(component: str) -> Limits:
    base = _BASE[component]
    env = _env_interval()
    if env and component in _FOLLOWS_GLOBAL_ENV:
        return Limits(base.clamp(max(env, base.default)), base.minimum, base.maximum)
    return base


def all_limits() -> dict[str, Limits]:
    return {c: limits_for(c) for c in _BASE}

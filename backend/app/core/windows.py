"""K3: is this device (or one of its components) suppressed right now?

The real check (Task 3.1): a maintenance occurrence covering the device and
the component. Two separate effects, because a window may stop one and not
the other:

- polling (`suppressed_devices`, `suppressed_components`): the scheduler
  does not run the job. It writes no metrics, moves no failure counters and
  records no state transitions, and re-queues the job for its next run.
- alarms (`is_suppressed`, `suppressing_window`): the pipeline stores the
  alarm as suppressed with `suppressed_by = window:<id>`, and releases it
  when the window ends (pipeline sweep).

Stopping the SLA clock is not decided here: availability subtracts the
occurrences itself (`app.maintenance.service.sla_pauses`).

A failure to read the windows never stops polling or alarms: every function
here answers "not suppressed" on error, and logs it.
"""
from __future__ import annotations

import logging
from datetime import datetime

from app.maintenance import service

log = logging.getLogger("nms.windows")


async def _safe(coro, default):
    try:
        return await coro
    except Exception as e:
        log.warning("maintenance check failed, treating as not in maintenance: %r", e)
        return default


async def suppressing_window(device_id: int, component: str | None, at: datetime) -> str | None:
    """`window:<id>` of the first active window that hides this alarm, else None."""
    occs = await _safe(service.matching(device_id, at), [])
    for o in occs:
        if o.suppress_alarms and o.hits(component):
            return f"window:{o.window_id}" if o.window_id is not None else f"window:occ{o.id}"
    return None


async def is_suppressed(device_id: int, component: str | None, at: datetime) -> bool:
    """Whether alarms for `component` of `device_id` (None: device-wide) are hidden."""
    return await suppressing_window(device_id, component, at) is not None


async def suppressed_devices(at: datetime) -> set[int]:
    """Every device whose polling is stopped in full at `at` (one call per tick)."""
    covered = await _safe(service.covered_devices(at), {})
    return {d for d, occs in covered.items()
            if any(o.suppress_polling and o.whole_device for o in occs)}


async def suppressed_components(at: datetime) -> dict[int, frozenset[str]]:
    """Devices with only some components' polling stopped: device -> components."""
    covered = await _safe(service.covered_devices(at), {})
    out: dict[int, frozenset[str]] = {}
    for d, occs in covered.items():
        comps = set()
        for o in occs:
            if o.suppress_polling and not o.whole_device:
                comps |= o.components
        if comps:
            out[d] = frozenset(comps)
    return out


async def in_maintenance(at: datetime) -> dict[int, list]:
    """Device -> the active occurrences covering it (badges, lists)."""
    return await _safe(service.covered_devices(at), {})

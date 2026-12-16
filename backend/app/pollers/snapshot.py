"""A remote poller's plan inputs, as JSON (Task 10.1).

The central side builds exactly what its own scheduler would load -- the
same devices, SNMP communities, scopes, policies and profiles -- restricted
to the devices the node should poll now, and ships it; the remote side turns
it back into a scheduler Snapshot. Remote pollers therefore follow every
polling policy and profile set in the UI with no extra configuration.
"""
from __future__ import annotations

import os
from dataclasses import asdict
from datetime import datetime, time, timezone

from app.collection.contract import DeviceRef
from app.collection.policy import DeviceScope, PolicyIndex, PolicyRow, ProfileDef, WindowDef

FORMAT = 1


def _t(v: time) -> str:
    return v.strftime("%H:%M:%S")


def to_config(snap, *, node: str, config_version: int, suppressed=None, parts=None) -> dict:
    return {
        "format": FORMAT,
        "node": node,
        "config_version": config_version,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "poll_interval_seconds": int(os.environ.get("POLL_INTERVAL_SECONDS") or 60),
        "devices": [asdict(d) for d in snap.devices.values()],
        "scopes": [{**asdict(s), "branch_chain": list(s.branch_chain)} for s in snap.scopes.values()],
        "policies": [asdict(p) for p in snap.index.by_key.values()],
        "profiles": [{"id": p.id, "name": p.name, "tz": p.tz, "default_interval": p.default_interval,
                      "windows": [{**asdict(w), "start": _t(w.start), "end": _t(w.end)}
                                  for w in p.windows]}
                     for p in snap.index.profiles.values()],
        "suppressed": sorted(suppressed or ()),
        "suppressed_parts": {str(k): sorted(v) for k, v in (parts or {}).items()},
    }


def from_config(cfg: dict):
    from app.collection.scheduler import Snapshot

    if cfg.get("format") != FORMAT:
        raise ValueError(f"unsupported config format {cfg.get('format')!r}")
    devices = {d["id"]: DeviceRef(**d) for d in cfg.get("devices") or []}
    scopes = {s["device_id"]: DeviceScope(device_id=s["device_id"], group_id=s.get("group_id"),
                                          branch_chain=tuple(s.get("branch_chain") or ()),
                                          is_critical=bool(s.get("is_critical")))
              for s in cfg.get("scopes") or []}
    profiles = [ProfileDef(id=p["id"], name=p["name"], tz=p["tz"],
                           default_interval=p.get("default_interval"),
                           windows=tuple(WindowDef(name=w["name"], days=w["days"],
                                                   start=time.fromisoformat(w["start"]),
                                                   end=time.fromisoformat(w["end"]),
                                                   interval=w.get("interval"),
                                                   position=w.get("position", 0))
                                         for w in p.get("windows") or ()))
                for p in cfg.get("profiles") or []]
    index = PolicyIndex.build([PolicyRow(**p) for p in cfg.get("policies") or []], profiles)
    return Snapshot(devices=devices, scopes=scopes, index=index)


async def build_for_node(node) -> dict:
    """The config document for one node, from the live database."""
    from app.collection.scheduler import load_snapshot
    from app.core import windows
    from app.core.database import AsyncSessionLocal
    from app.pollers import assign

    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        ids = await assign.node_devices(session, node.id, now)
    snap = await load_snapshot(device_ids=ids)
    suppressed = {d for d in await windows.suppressed_devices(now) if d in ids}
    parts = {d: c for d, c in (await windows.suppressed_components(now)).items() if d in ids}
    return to_config(snap, node=node.name, config_version=node.config_version or 1,
                     suppressed=suppressed, parts=parts)

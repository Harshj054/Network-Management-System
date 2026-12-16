"""Maintenance windows: occurrences, the shared cache, and who is covered (Task 3.1).

Occurrences are materialised `HORIZON_DAYS` ahead by the API on every write
and topped up hourly by the poller. Past occurrences are never rewritten:
editing or deleting a window ends a running occurrence now and replaces only
the future ones, so an SLA figure already reported stays reproducible.

The K3 check (`app.core.windows`) asks this module, through a cache: the
next two days of occurrences are kept in Redis (`maint:occurrences`) and in
each process, reloaded when `maint:version` changes. Without Redis every
process reads the database instead, at most every `LOCAL_TTL` seconds.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from app.maintenance.schedule import Rule, expand

log = logging.getLogger("nms.maintenance")

HORIZON_DAYS = 35
CACHE_KEY = "maint:occurrences"
VERSION_KEY = "maint:version"
CHANNEL = "maintenance"
CACHE_BEFORE = timedelta(days=7)     # cached range: now - 7 d ... now + 2 d
CACHE_AFTER = timedelta(days=2)
LOCAL_TTL = 15.0                     # seconds a process trusts its copy
SCOPE_TTL = 120.0

COMPONENTS = ("availability", "system", "interfaces", "storage", "processes", "vendor",
              "inventory")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Occ:
    id: int
    window_id: int | None
    name: str
    starts_at: datetime
    ends_at: datetime
    scope_type: str
    scope_ids: frozenset[int]
    components: frozenset[str] | None
    suppress_polling: bool
    suppress_alarms: bool
    pause_sla: bool

    @classmethod
    def from_row(cls, r) -> "Occ":
        return cls(id=r.id, window_id=r.window_id, name=r.name, starts_at=r.starts_at,
                   ends_at=r.ends_at, scope_type=r.scope_type,
                   scope_ids=frozenset(r.scope_ids or ()),
                   components=frozenset(r.components) if r.components else None,
                   suppress_polling=r.suppress_polling, suppress_alarms=r.suppress_alarms,
                   pause_sla=r.pause_sla)

    def to_dict(self) -> dict:
        return {"id": self.id, "window_id": self.window_id, "name": self.name,
                "starts_at": self.starts_at.isoformat(), "ends_at": self.ends_at.isoformat(),
                "scope_type": self.scope_type, "scope_ids": sorted(self.scope_ids),
                "components": sorted(self.components) if self.components else None,
                "suppress_polling": self.suppress_polling,
                "suppress_alarms": self.suppress_alarms, "pause_sla": self.pause_sla}

    @classmethod
    def from_dict(cls, d: dict) -> "Occ":
        return cls(id=d["id"], window_id=d["window_id"], name=d["name"],
                   starts_at=datetime.fromisoformat(d["starts_at"]),
                   ends_at=datetime.fromisoformat(d["ends_at"]), scope_type=d["scope_type"],
                   scope_ids=frozenset(d["scope_ids"] or ()),
                   components=frozenset(d["components"]) if d["components"] else None,
                   suppress_polling=d["suppress_polling"], suppress_alarms=d["suppress_alarms"],
                   pause_sla=d["pause_sla"])

    def active(self, at: datetime) -> bool:
        return self.starts_at <= at < self.ends_at

    def covers(self, device_id: int, scope) -> bool:
        """`scope` is the device's DeviceScope (group, branch chain) or None."""
        if self.scope_type == "all":
            return True
        if self.scope_type == "device":
            return device_id in self.scope_ids
        if scope is None:
            return False
        if self.scope_type == "group":
            return scope.group_id in self.scope_ids
        return any(b in self.scope_ids for b in scope.branch_chain)

    def hits(self, component: str | None) -> bool:
        """Whether a job or alarm of `component` is inside this window's effect.
        None (a device-wide alarm) is hit only by a whole-device window."""
        if self.components is None:
            return True
        return component is not None and component in self.components

    @property
    def whole_device(self) -> bool:
        return self.components is None

    @property
    def stops_sla(self) -> bool:
        """The SLA clock stops only when reachability itself is in maintenance."""
        return self.stops_clock(("availability",))

    def stops_clock(self, components) -> bool:
        """For an SLA measured from these components (links: interfaces too)."""
        return self.pause_sla and (self.components is None
                                   or any(c in self.components for c in components))


# ── Materialising ──────────────────────────────────────────────────────────

def _snapshot(w) -> dict:
    return dict(window_id=w.id, name=w.name, scope_type=w.scope_type,
                scope_ids=list(w.scope_ids) if w.scope_ids else None,
                components=list(w.components) if w.components else None,
                suppress_polling=w.suppress_polling, suppress_alarms=w.suppress_alarms,
                pause_sla=w.pause_sla)


async def materialise(session, window, now: datetime | None = None, *, removed: bool = False) -> None:
    """Bring one window's occurrences in line with its definition.

    Past occurrences stay as they are. A running one is updated in place if
    the new schedule still has it, and otherwise ended now. Future ones are
    replaced. `removed` (or a disabled window) leaves nothing ahead.
    """
    from app.models.maintenance import MaintenanceOccurrence as O
    now = now or utcnow()
    wanted: list[tuple[datetime, datetime]] = []
    if not removed and window.enabled:
        wanted = expand(Rule.of(window), now - timedelta(days=8),
                        now + timedelta(days=HORIZON_DAYS))
    wanted_by_start = {s: e for s, e in wanted}

    running = (await session.execute(select(O).where(
        O.window_id == window.id, O.starts_at <= now, O.ends_at > now))).scalars().all()
    running_starts = {o.starts_at for o in running}
    for occ in running:
        end = wanted_by_start.get(occ.starts_at)
        if end is not None and end > now:
            occ.ends_at = end
            for k, v in _snapshot(window).items():
                setattr(occ, k, v)
        else:
            occ.ends_at = now
            occ.ended_early_at = now
    await session.execute(delete(O).where(O.window_id == window.id, O.starts_at > now))
    snap = _snapshot(window)
    # Future occurrences, and the one running now if it has no row yet (a
    # window created or re-enabled part-way through). Spans already over
    # are never written after the fact: that would rewrite SLA history.
    for s, e in wanted:
        if s > now or (s <= now < e and s not in running_starts):
            session.add(O(starts_at=s, ends_at=e, **snap))
    await session.flush()


async def end_now(session, window, now: datetime | None = None) -> int:
    """Stop the running occurrence of `window` (the window itself stays)."""
    from app.models.maintenance import MaintenanceOccurrence as O
    now = now or utcnow()
    rows = (await session.execute(select(O).where(
        O.window_id == window.id, O.starts_at <= now, O.ends_at > now))).scalars().all()
    for occ in rows:
        occ.ends_at = now
        occ.ended_early_at = now
    await session.flush()
    return len(rows)


async def top_up(session, now: datetime | None = None) -> int:
    """Add occurrences that have come inside the horizon (hourly)."""
    from app.models.maintenance import MaintenanceOccurrence as O
    from app.models.maintenance import MaintenanceWindow as W
    now = now or utcnow()
    added = 0
    windows = (await session.execute(select(W).where(
        W.enabled.is_(True), W.recurrence != "none"))).scalars().all()
    for w in windows:
        have = set((await session.execute(select(O.starts_at).where(
            O.window_id == w.id, O.starts_at > now))).scalars().all())
        snap = _snapshot(w)
        for s, e in expand(Rule.of(w), now, now + timedelta(days=HORIZON_DAYS)):
            if s > now and s not in have:
                session.add(O(starts_at=s, ends_at=e, **snap))
                added += 1
    await session.flush()
    return added


async def occurrences_between(session, start: datetime, end: datetime) -> list[Occ]:
    from app.models.maintenance import MaintenanceOccurrence as O
    rows = (await session.execute(select(O).where(
        O.starts_at < end, O.ends_at > start).order_by(O.starts_at))).scalars().all()
    return [Occ.from_row(r) for r in rows]


# ── The shared cache ───────────────────────────────────────────────────────

class Cache:
    """Process copy of the cached occurrences plus every device's scope."""

    def __init__(self):
        self.items: list[Occ] = []
        self.lo = self.hi = None
        self.version: str | None = None
        self.loaded_mono = -1e9
        self.scopes: dict = {}
        self.scopes_mono = -1e9
        self._redis = None
        self._redis_failed_mono = -1e9

    def invalidate(self) -> None:
        self.loaded_mono = -1e9
        self.scopes_mono = -1e9
        self.version = None

    async def redis(self):
        if self._redis is False:
            return None
        if time.monotonic() - self._redis_failed_mono < 60:
            return None
        if self._redis is None:
            try:
                import redis.asyncio as aioredis
                from app.core.config import settings
                self._redis = aioredis.from_url(settings.REDIS_URL, socket_timeout=2,
                                                socket_connect_timeout=2)
            except Exception:
                self._redis = False
                return None
        return self._redis

    def _redis_down(self, e) -> None:
        if time.monotonic() - self._redis_failed_mono > 600:
            log.warning("maintenance: Redis unavailable (%r); reading windows from the database", e)
        self._redis_failed_mono = time.monotonic()

    async def ensure(self, at: datetime) -> list[Occ] | None:
        """The cached occurrences, if `at` is inside the cached range; else None."""
        mono = time.monotonic()
        fresh = mono - self.loaded_mono < LOCAL_TTL
        in_range = self.lo is not None and self.lo <= at < self.hi
        if fresh and in_range:
            return self.items
        r = await self.redis()
        version = None
        if r is not None:
            try:
                raw_v = await r.get(VERSION_KEY)
                version = raw_v.decode() if isinstance(raw_v, bytes) else (raw_v or "0")
                if version == self.version and in_range and mono - self.loaded_mono < 300:
                    self.loaded_mono = mono
                    return self.items
                raw = await r.get(CACHE_KEY)
                if raw:
                    doc = json.loads(raw)
                    if doc.get("version") == version:
                        lo, hi = (datetime.fromisoformat(doc["from"]),
                                  datetime.fromisoformat(doc["to"]))
                        if lo <= at < hi and hi - utcnow() > timedelta(hours=1):
                            self.items = [Occ.from_dict(d) for d in doc["items"]]
                            self.lo, self.hi, self.version = lo, hi, version
                            self.loaded_mono = mono
                            return self.items
            except Exception as e:
                self._redis_down(e)
                r = None
        now = utcnow()
        lo, hi = now - CACHE_BEFORE, now + CACHE_AFTER
        if not (lo <= at < hi):
            return None
        await self._load_db(lo, hi, version, r)
        return self.items

    async def _load_db(self, lo, hi, version, r) -> None:
        from app.core.database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            self.items = await occurrences_between(session, lo, hi)
        self.lo, self.hi, self.version = lo, hi, version
        self.loaded_mono = time.monotonic()
        if r is not None:
            try:
                await r.set(CACHE_KEY, json.dumps({
                    "version": version or "0", "from": lo.isoformat(), "to": hi.isoformat(),
                    "items": [o.to_dict() for o in self.items]}), ex=3600)
            except Exception as e:
                self._redis_down(e)

    async def scope_map(self) -> dict:
        if time.monotonic() - self.scopes_mono < SCOPE_TTL:
            return self.scopes
        from app.alarms.pipeline import _load_scopes
        from app.core.database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            self.scopes = await _load_scopes(session)
        self.scopes_mono = time.monotonic()
        return self.scopes


CACHE = Cache()


async def occurrences_at(at: datetime) -> list[Occ]:
    """Occurrences active at `at` (cache first, database for far-off times)."""
    items = await CACHE.ensure(at)
    if items is None:
        from app.core.database import AsyncSessionLocal
        async with AsyncSessionLocal() as session:
            items = await occurrences_between(session, at, at + timedelta(seconds=1))
    return [o for o in items if o.active(at)]


async def matching(device_id: int, at: datetime) -> list[Occ]:
    occs = await occurrences_at(at)
    if not occs:
        return []
    scopes = await CACHE.scope_map() if any(o.scope_type in ("group", "branch") for o in occs) else {}
    scope = scopes.get(device_id)
    return [o for o in occs if o.covers(device_id, scope)]


async def covered_devices(at: datetime) -> dict[int, list[Occ]]:
    """Every device inside at least one active occurrence, with those occurrences."""
    occs = await occurrences_at(at)
    if not occs:
        return {}
    out: dict[int, list[Occ]] = {}
    wide = [o for o in occs if o.scope_type != "device"]
    for o in occs:
        if o.scope_type == "device":
            for d in o.scope_ids:
                out.setdefault(d, []).append(o)
    if wide:
        scopes = await CACHE.scope_map()
        for dev_id, scope in scopes.items():
            for o in wide:
                if o.covers(dev_id, scope):
                    out.setdefault(dev_id, []).append(o)
    return out


async def changed(redis=None) -> None:
    """After any write: bump the version, drop the shared copy, tell the UI (K4)."""
    from app.core import realtime
    CACHE.invalidate()
    r = redis or await CACHE.redis()
    if r is None:
        return
    try:
        await r.incr(VERSION_KEY)
        await r.delete(CACHE_KEY)
    except Exception as e:
        CACHE._redis_down(e)
        return
    await realtime.publish(r, realtime.MaintenanceEvent(change="config"))


# ── For availability and SLA ───────────────────────────────────────────────

async def sla_pauses(session, start: datetime, end: datetime, device_ids=None,
                     components=("availability",)) -> dict[int, list[tuple[datetime, datetime]]]:
    """Per device, the periods inside [start, end] when its SLA clock was stopped."""
    occs = [o for o in await occurrences_between(session, start, end)
            if o.stops_clock(components)]
    if not occs:
        return {}
    wanted = set(device_ids) if device_ids else None
    scopes = None
    if any(o.scope_type != "device" for o in occs):
        from app.alarms.pipeline import _load_scopes
        scopes = await _load_scopes(session)
    out: dict[int, list[tuple[datetime, datetime]]] = {}

    def add(dev, o):
        if wanted is not None and dev not in wanted:
            return
        out.setdefault(dev, []).append((max(o.starts_at, start), min(o.ends_at, end)))

    for o in occs:
        if o.scope_type == "device":
            for d in o.scope_ids:
                add(d, o)
        else:
            for d, sc in scopes.items():
                if o.covers(d, sc):
                    add(d, o)
    return {d: merge(spans) for d, spans in out.items()}


def merge(spans) -> list[tuple[datetime, datetime]]:
    """Sorted, non-overlapping union of (from, to) spans."""
    out: list[list] = []
    for s, e in sorted(spans):
        if e <= s:
            continue
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


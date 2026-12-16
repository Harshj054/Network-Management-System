"""The alarm pipeline behind K1 (RFP #10, #13).

`raise_()` takes one report of a problem through, in order:

  1. K3 maintenance window  -> stored as suppressed ("window")
  2. suppression rules      -> "drop" (counted, not stored) or suppressed ("rule:<id>")
  3. de-duplication         -> an open row with the same key is updated:
                               count, last seen, severity, message
  4. raise hold             -> polled sources must still be bad `hold` seconds
                               later; a clear in that time leaves no trace
  5. correlation            -> a device whose parent chain has an open
                               "unreachable" alarm is folded under it
  6. flood control          -> past the per-device or estate limit, alarms
                               are folded under one summary alarm
  7. insert as active, and publish (K4)

`clear()` honours a clear hold (a new raise in that time cancels it), then
closes the row. Children folded under an alarm are released, not lost:
flood children when the summary clears, correlated children once the
parent has been back for the grace period and they are still bad.

Hold, clear and flood bookkeeping lives in Redis, so the API, the poller and
the syslog receiver share it. Without Redis the pipeline fails open: no
hold and no flood counting, never a hidden alarm.

Not audited: these are the system's own decisions, visible on every row in
`state`, `suppressed_by` and `cleared_reason`.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.alarms.contract import AlarmEvent, Severity
from app.alarms.suppression import RuleDef, first_match
from app.core import realtime
from app.core.windows import is_suppressed, suppressing_window

log = logging.getLogger("alarms")

PENDING = "alarm:pending"
CLEARING = "alarm:clearing"
CONFIG_VERSION = "alarm:config_version"
MAINT_ACTIVE = "alarm:maint_active"
CONFIG_CHANNEL = "alarm_config"
DROPPED = "alarm:dropped:{}"
FLOOD_DEVICE = "alarm:flood:device:{}"
FLOOD_GLOBAL = "alarm:flood:global"

MAX_PARENT_DEPTH = 5
CONFIG_TTL = 300          # reload settings and rules at least this often (s)
CONFIG_CHECK = 5          # look at the version key at most this often (s)
# Sources that report once and never clear by themselves: a hold would
# either never be met or hide every message (decision 17).
ONE_SHOT_SOURCES = frozenset({"syslog", "trap", "event"})


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ── Settings ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Settings:
    hold_raise_seconds_default: int = 0
    hold_clear_seconds_default: int = 0
    hold_overrides: dict = field(default_factory=dict)
    flood_device_limit: int = 20
    flood_device_window_s: int = 60
    flood_global_limit: int = 200
    flood_global_window_s: int = 60
    flood_quiet_s: int = 120
    correlation_enabled: bool = True
    correlation_grace_s: int = 120

    @classmethod
    def from_row(cls, row) -> "Settings":
        if row is None:
            return cls()
        return cls(**{f: getattr(row, f) for f in cls.__dataclass_fields__})

    def hold(self, source: str) -> tuple[int, int]:
        """(raise, clear) hold in seconds for a source."""
        if source in ONE_SHOT_SOURCES or source in ("flood", "sla", "engine", "baseline"):
            return 0, 0
        o = (self.hold_overrides or {}).get(source) or {}
        return (int(o.get("raise", self.hold_raise_seconds_default) or 0),
                int(o.get("clear", self.hold_clear_seconds_default) or 0))


# ── Key-value store: Redis, or memory when there is none ───────────────────

class MemoryKV:
    """The handful of Redis commands the pipeline uses, in process memory.

    Used when no Redis client is given (tests, one-off scripts) and as the
    fallback when Redis errors, so one process stays self-consistent.
    """

    def __init__(self):
        self.h: dict[str, dict[str, str]] = {}
        self.z: dict[str, dict[str, float]] = {}
        self.kv: dict[str, str] = {}
        self.published: list[tuple[str, str]] = []

    async def hset(self, name, key, value):
        self.h.setdefault(name, {})[key] = value

    async def hget(self, name, key):
        return self.h.get(name, {}).get(key)

    async def hdel(self, name, key):
        return 1 if self.h.get(name, {}).pop(key, None) is not None else 0

    async def hgetall(self, name):
        return dict(self.h.get(name, {}))

    async def zadd(self, name, mapping):
        self.z.setdefault(name, {}).update(mapping)

    async def zremrangebyscore(self, name, lo, hi):
        z = self.z.get(name, {})
        lo = float("-inf") if lo == "-inf" else float(lo)
        for k in [k for k, s in z.items() if lo <= s <= float(hi)]:
            del z[k]

    async def zcard(self, name):
        return len(self.z.get(name, {}))

    async def expire(self, name, seconds):
        return True

    async def incr(self, name):
        self.kv[name] = str(int(self.kv.get(name, "0")) + 1)
        return int(self.kv[name])

    async def get(self, name):
        return self.kv.get(name)

    async def set(self, name, value, **_):
        self.kv[name] = value
        return True

    async def publish(self, channel, message):
        self.published.append((channel, message))


class SafeKV:
    """Redis with a memory fallback: an error is logged once, never raised."""

    def __init__(self, primary, fallback: MemoryKV):
        self.primary, self.fallback = primary, fallback
        self._warned = False

    def __getattr__(self, name):
        async def call(*args, **kwargs):
            if self.primary is not None:
                try:
                    out = await getattr(self.primary, name)(*args, **kwargs)
                    if isinstance(out, bytes):
                        return out.decode()
                    if isinstance(out, dict):
                        return {(k.decode() if isinstance(k, bytes) else k):
                                (v.decode() if isinstance(v, bytes) else v) for k, v in out.items()}
                    return out
                except Exception as e:
                    if not self._warned:
                        log.warning("alarms: Redis unavailable (%r); holds and flood "
                                    "counting are per-process until it is back", e)
                        self._warned = True
            return await getattr(self.fallback, name)(*args, **kwargs)
        return call


# ── Outcome ─────────────────────────────────────────────────────────────────

@dataclass
class Outcome:
    # inserted | updated | pending | dropped | ignored | clear_pending |
    # cleared | cancelled | noop
    action: str
    alert_id: int | None = None
    state: str | None = None
    suppressed_by: str | None = None


# ── The pipeline ────────────────────────────────────────────────────────────

class Pipeline:
    def __init__(self, session_factory=None, clock=utcnow, mono=time.monotonic):
        if session_factory is None:
            from app.core.database import AsyncSessionLocal
            session_factory = AsyncSessionLocal
        self.session_factory = session_factory
        self.clock = clock
        self.mono = mono
        self.memory = MemoryKV()
        self.settings = Settings()
        self.rules: list[RuleDef] = []
        self.scopes: dict[int, object] = {}
        self._version: str | None = None
        self._loaded_mono: float | None = None
        self._checked_mono: float | None = None

    # ── plumbing ──

    def kv(self, redis) -> SafeKV:
        return SafeKV(redis, self.memory)

    @asynccontextmanager
    async def _db(self, session):
        if session is not None:
            yield session
            await session.flush()
            return
        async with self.session_factory() as s:
            yield s
            await s.commit()

    def invalidate(self) -> None:
        """Reload settings and rules on the next call (tests, API writes)."""
        self._loaded_mono = None

    async def refresh_config(self, kv: SafeKV, *, force: bool = False) -> None:
        now = self.mono()
        stale = self._loaded_mono is None or now - self._loaded_mono >= CONFIG_TTL
        if not stale and not force:
            if self._checked_mono is not None and now - self._checked_mono < CONFIG_CHECK:
                return
            self._checked_mono = now
            version = await kv.get(CONFIG_VERSION)
            if version == self._version:
                return
        await self._load(kv)

    async def _load(self, kv: SafeKV) -> None:
        from app.models.alarm import AlarmSettings, SuppressionRule
        async with self.session_factory() as s:
            self.settings = Settings.from_row(await s.get(AlarmSettings, 1))
            rows = (await s.execute(select(SuppressionRule).order_by(SuppressionRule.id))).scalars().all()
            self.rules = [RuleDef.from_row(r) for r in rows]
            if any(r.scope_type in ("group", "branch") for r in self.rules):
                self.scopes = await _load_scopes(s)
            else:
                self.scopes = {}
        self._version = await kv.get(CONFIG_VERSION)
        self._loaded_mono = self._checked_mono = self.mono()

    async def _device_info(self, db, device_id: int | None) -> tuple[str | None, str]:
        if device_id is None:
            return None, "the estate"
        from app.models.device import Device
        dev = await db.get(Device, device_id)
        return (dev.ip_address, dev.label) if dev else (None, f"device #{device_id}")

    # ── raise ──

    async def raise_(self, event: AlarmEvent, *, session=None, redis=None) -> Outcome:
        if not event.severity.is_alarm:
            return Outcome("ignored")
        kv = self.kv(redis)
        await self.refresh_config(kv)
        at = event.at

        # 1. Maintenance windows (K3, Task 3.1).
        state, why = "active", None
        if event.device_id is not None:
            window = await suppressing_window(event.device_id, _component(event), at)
            if window is not None:
                state, why = "suppressed", window

        # 2. Suppression rules.
        rule = first_match(self.rules, device_id=event.device_id, severity=event.severity.value,
                           source=event.source, metric_name=event.metric_name,
                           message=event.message, at=at,
                           scope=self.scopes.get(event.device_id))
        if rule is not None:
            if rule.action == "drop":
                await kv.incr(DROPPED.format(rule.id))
                return Outcome("dropped", suppressed_by=f"rule:{rule.id}")
            if state == "active":
                state, why = "suppressed", f"rule:{rule.id}"

        pubs: list = []
        async with self._db(session) as db:
            # 3. De-duplication.
            outcome = await self._dedup(db, kv, event, pubs)
            if outcome is None:
                # 4. Raise hold.
                hold_raise, _ = self.settings.hold(event.source)
                first_seen = at
                if hold_raise > 0:
                    raw = await kv.hget(PENDING, event.dedup_key)
                    pending = json.loads(raw) if raw else None
                    if pending is None:
                        await kv.hset(PENDING, event.dedup_key, json.dumps(
                            {"first_at": at.isoformat(), "event": event.to_dict(),
                             "state": state, "why": why}))
                        return Outcome("pending", state=state, suppressed_by=why)
                    first_seen = datetime.fromisoformat(pending["first_at"])
                    if at < first_seen + timedelta(seconds=hold_raise):
                        pending.update(event=event.to_dict(), state=state, why=why)
                        await kv.hset(PENDING, event.dedup_key, json.dumps(pending))
                        return Outcome("pending", state=state, suppressed_by=why)
                    if not await kv.hdel(PENDING, event.dedup_key):
                        return Outcome("pending")   # the sweep promoted it meanwhile
                outcome = await self._insert(db, kv, event, state, why, first_seen, pubs)
        for p in pubs:
            await realtime.publish(redis, p)
        return outcome

    async def _open_row(self, db, key: str, lock: bool = True):
        from app.models.active_alert import ActiveAlert
        stmt = select(ActiveAlert).where(ActiveAlert.dedup_key == key,
                                         ActiveAlert.resolved_at.is_(None))
        if lock:
            stmt = stmt.with_for_update()
        return (await db.execute(stmt)).scalars().first()

    async def _dedup(self, db, kv, event: AlarmEvent, pubs) -> Outcome | None:
        row = await self._open_row(db, event.dedup_key)
        if row is None:
            return None
        # A raise during a clear hold means the alarm never ended: cancel the
        # clear and leave the count alone.
        cancelled = await kv.hdel(CLEARING, event.dedup_key)
        changed = row.severity != event.severity.value
        if not cancelled and not changed:
            row.count = (row.count or 1) + 1
        row.last_seen_at = event.at
        row.severity = event.severity.value
        row.message = event.message
        if event.value is not None:
            row.value = event.value
        pubs.append(_update_event(row))
        return Outcome("updated", alert_id=row.id, state=row.state, suppressed_by=row.suppressed_by)

    async def _insert(self, db, kv, event: AlarmEvent, state: str, why: str | None,
                      first_seen: datetime, pubs) -> Outcome:
        from app.models.active_alert import ActiveAlert
        at = event.at
        parent_id = None

        # 5. Correlation: a device behind an unreachable one.
        if state == "active" and self.settings.correlation_enabled and event.device_id is not None:
            parent = await self._ancestor_outage(db, event.device_id)
            if parent is not None:
                state, why, parent_id = "suppressed", f"parent:{parent.id}", parent.id

        # 6. Flood control: counts new active alarms only.
        if state == "active" and event.source != "flood":
            summary = await self._flood(db, kv, event, pubs)
            if summary is not None:
                state, why, parent_id = "suppressed", summary.dedup_key, summary.id

        rule_id = None
        if event.rule_ref.startswith("alert_rule:"):
            try:
                rule_id = int(event.rule_ref.split(":", 1)[1])
            except ValueError:
                rule_id = None
        row = ActiveAlert(
            device_id=event.device_id, alert_rule_id=rule_id, message=event.message,
            severity=event.severity.value, triggered_at=at, source=event.source,
            dedup_key=event.dedup_key, labels=dict(event.labels), metric_name=event.metric_name,
            value=event.value, state=state, count=1, first_seen_at=first_seen, last_seen_at=at,
            parent_alert_id=parent_id, suppressed_by=why,
        )
        try:
            async with db.begin_nested():
                db.add(row)
                await db.flush()
        except IntegrityError:
            # Another process opened the same problem a moment ago.
            outcome = await self._dedup(db, kv, event, pubs)
            return outcome or Outcome("noop")

        if state == "active":
            ip, _ = await self._device_info(db, event.device_id)
            pubs.append(realtime.AlertEvent(
                alert_id=row.id, device_id=row.device_id, ip_address=ip, severity=row.severity,
                message=row.message, triggered_at=at, source=row.source, count=1,
                state=state, parent_alert_id=None))
            log.warning("ALARM [%s] %s", row.severity, row.message)
        else:
            pubs.append(_update_event(row))

        # 5b. The reverse case: this device just went down; fold in what its
        # descendants raised in the last grace period.
        if (event.source == "availability" and state == "active"
                and self.settings.correlation_enabled and event.device_id is not None):
            await self._adopt_children(db, row, pubs)
        return Outcome("inserted", alert_id=row.id, state=state, suppressed_by=why)

    # ── correlation ──

    async def _parent_chain(self, db, device_id: int) -> list[int]:
        from app.models.device import Device
        chain: list[int] = []
        current = device_id
        for _ in range(MAX_PARENT_DEPTH):
            parent = (await db.execute(select(Device.parent_device_id)
                                       .where(Device.id == current))).scalar_one_or_none()
            if parent is None or parent == device_id or parent in chain:
                break
            chain.append(parent)
            current = parent
        return chain

    async def _descendants(self, db, device_id: int) -> list[int]:
        from app.models.device import Device
        seen: set[int] = {device_id}
        frontier = [device_id]
        out: list[int] = []
        for _ in range(MAX_PARENT_DEPTH):
            if not frontier:
                break
            kids = (await db.execute(select(Device.id).where(
                Device.parent_device_id.in_(frontier)))).scalars().all()
            frontier = [k for k in kids if k not in seen]
            seen.update(frontier)
            out.extend(frontier)
        return out

    async def _ancestor_outage(self, db, device_id: int):
        """The nearest ancestor's open "unreachable" alarm, if any."""
        from app.models.active_alert import ActiveAlert
        chain = await self._parent_chain(db, device_id)
        if not chain:
            return None
        rows = (await db.execute(select(ActiveAlert).where(
            ActiveAlert.device_id.in_(chain), ActiveAlert.source == "availability",
            ActiveAlert.resolved_at.is_(None)))).scalars().all()
        by_dev = {r.device_id: r for r in rows}
        for dev in chain:
            if dev in by_dev:
                return by_dev[dev]
        return None

    async def _adopt_children(self, db, parent_row, pubs) -> None:
        from app.models.active_alert import ActiveAlert
        descendants = await self._descendants(db, parent_row.device_id)
        if not descendants:
            return
        since = parent_row.triggered_at - timedelta(seconds=self.settings.correlation_grace_s)
        rows = (await db.execute(select(ActiveAlert).where(
            ActiveAlert.device_id.in_(descendants), ActiveAlert.resolved_at.is_(None),
            ActiveAlert.state == "active", ActiveAlert.first_seen_at >= since,
            ActiveAlert.id != parent_row.id).with_for_update())).scalars().all()
        for r in rows:
            r.state, r.suppressed_by, r.parent_alert_id = "suppressed", f"parent:{parent_row.id}", parent_row.id
            pubs.append(_update_event(r))

    # ── flood control ──

    async def _count(self, kv, key: str, at: datetime, window: int) -> int:
        ts = at.timestamp()
        await kv.zadd(key, {f"{ts}:{uuid.uuid4().hex[:8]}": ts})
        await kv.zremrangebyscore(key, "-inf", ts - window)
        await kv.expire(key, window * 2 + 60)
        return int(await kv.zcard(key) or 0)

    async def _flood(self, db, kv, event: AlarmEvent, pubs):
        s = self.settings
        at = event.at
        if event.device_id is not None:
            key = f"flood:device:{event.device_id}"
            open_summary = await self._open_row(db, key)
            n = await self._count(kv, FLOOD_DEVICE.format(event.device_id), at, s.flood_device_window_s)
            if open_summary is not None or n > s.flood_device_limit:
                return await self._summary(db, open_summary, key, event, n,
                                           s.flood_device_window_s, pubs)
        key = "flood:global"
        open_summary = await self._open_row(db, key)
        n = await self._count(kv, FLOOD_GLOBAL, at, s.flood_global_window_s)
        if open_summary is not None or n > s.flood_global_limit:
            return await self._summary(db, open_summary, key, event, n,
                                       s.flood_global_window_s, pubs)
        return None

    async def _summary(self, db, row, key: str, event: AlarmEvent, n: int, window: int, pubs):
        from app.models.active_alert import ActiveAlert
        device_id = event.device_id if key.startswith("flood:device:") else None
        _, label = await self._device_info(db, device_id)
        at = event.at
        if row is None:
            row = ActiveAlert(
                device_id=device_id, message=f"Alarm flood on {label}: {n} alarms in {window} s",
                severity=event.severity.value, triggered_at=at, source="flood", dedup_key=key,
                labels={}, state="active", count=n, first_seen_at=at, last_seen_at=at,
            )
            db.add(row)
            await db.flush()
            ip, _ = await self._device_info(db, device_id)
            pubs.append(realtime.AlertEvent(
                alert_id=row.id, device_id=device_id, ip_address=ip, severity=row.severity,
                message=row.message, triggered_at=at, source="flood", count=n))
            log.warning("ALARM FLOOD %s", row.message)
            return row
        # Folding another alarm in: keep the highest severity seen.
        if Severity.parse(event.severity).rank > Severity.parse(row.severity, Severity.WARNING).rank:
            row.severity = event.severity.value
        row.count = max(n, (row.count or 0) + 1)
        row.last_seen_at = at
        row.message = f"Alarm flood on {label}: {row.count} alarms in {window} s"
        pubs.append(_update_event(row))
        return row

    # ── clear ──

    async def clear(self, dedup_key: str, at: datetime, *, message: str | None = None,
                    reason: str = "condition", session=None, redis=None) -> Outcome:
        kv = self.kv(redis)
        await self.refresh_config(kv)
        # Still on hold: it never became an alarm, so nothing is shown.
        if await kv.hdel(PENDING, dedup_key):
            return Outcome("cancelled")
        pubs: list = []
        async with self._db(session) as db:
            row = await self._open_row(db, dedup_key)
            if row is None:
                return Outcome("noop")
            _, hold_clear = self.settings.hold(row.source)
            if hold_clear > 0 and reason == "condition":
                if await kv.hget(CLEARING, dedup_key) is None:
                    await kv.hset(CLEARING, dedup_key, json.dumps({
                        "deadline": (at + timedelta(seconds=hold_clear)).isoformat(),
                        "at": at.isoformat(), "message": message}))
                return Outcome("clear_pending", alert_id=row.id, state=row.state)
            await kv.hdel(CLEARING, dedup_key)
            await self._close(db, row, at, message, reason, pubs)
            outcome = Outcome("cleared", alert_id=row.id, state="cleared")
        for p in pubs:
            await realtime.publish(redis, p)
        return outcome

    async def _close(self, db, row, at: datetime, message: str | None, reason: str, pubs) -> None:
        from app.models.active_alert import ActiveAlert
        if reason == "condition" and (row.suppressed_by or "").startswith("parent:") and row.parent_alert_id:
            parent = await db.get(ActiveAlert, row.parent_alert_id)
            if parent is not None and parent.resolved_at is not None:
                reason = "parent_cleared"
        row.resolved_at = at
        row.state = "cleared"
        row.cleared_reason = reason
        if message:
            row.clear_message = message
        pubs.append(_update_event(row))
        if row.source == "flood":
            # The summary only clears after a quiet spell: whatever is still
            # open beneath it is real and is shown now.
            kids = (await db.execute(select(ActiveAlert).where(
                ActiveAlert.parent_alert_id == row.id, ActiveAlert.resolved_at.is_(None),
                ActiveAlert.state == "suppressed").with_for_update())).scalars().all()
            for kid in kids:
                await self._release(db, kid, pubs)

    async def _release(self, db, row, pubs) -> None:
        ip, _ = await self._device_info(db, row.device_id)
        row.state, row.suppressed_by, row.parent_alert_id = "active", None, None
        pubs.append(realtime.AlertEvent(
            alert_id=row.id, device_id=row.device_id, ip_address=ip, severity=row.severity,
            message=row.message, triggered_at=row.triggered_at, source=row.source,
            count=row.count or 1, state="active"))

    async def release(self, alert_id: int, *, session=None, redis=None) -> bool:
        """Unsuppress one alarm by hand (POST /alerts/{id}/unsuppress)."""
        from app.models.active_alert import ActiveAlert
        pubs: list = []
        async with self._db(session) as db:
            row = await db.get(ActiveAlert, alert_id, with_for_update=True)
            if row is None or row.resolved_at is not None or row.state != "suppressed":
                return False
            await self._release(db, row, pubs)
        for p in pubs:
            await realtime.publish(redis, p)
        return True

    async def close_by_hand(self, alert_id: int, at: datetime, *, session=None, redis=None) -> bool:
        from app.models.active_alert import ActiveAlert
        pubs: list = []
        kv = self.kv(redis)
        async with self._db(session) as db:
            row = await db.get(ActiveAlert, alert_id, with_for_update=True)
            if row is None or row.resolved_at is not None:
                return False
            if row.dedup_key:
                await kv.hdel(CLEARING, row.dedup_key)
            await self._close(db, row, at, None, "manual", pubs)
        for p in pubs:
            await realtime.publish(redis, p)
        return True

    # ── sweep ──

    async def sweep(self, redis=None, now: datetime | None = None) -> dict:
        """Promote due holds, finish due clears, end quiet floods, release
        what no longer has a reason to be hidden. Run every few seconds."""
        from app.models.active_alert import ActiveAlert
        from app.models.alarm import SuppressionRule
        kv = self.kv(redis)
        await self.refresh_config(kv)
        now = now or self.clock()
        s = self.settings
        stats = {"promoted": 0, "cleared": 0, "floods_ended": 0, "released": 0}

        for key, raw in (await kv.hgetall(PENDING)).items():
            try:
                pending = json.loads(raw)
                event = AlarmEvent.from_dict(pending["event"])
                first_at = datetime.fromisoformat(pending["first_at"])
            except Exception:
                await kv.hdel(PENDING, key)
                continue
            hold_raise, _ = s.hold(event.source)
            if now < first_at + timedelta(seconds=hold_raise):
                continue
            if not await kv.hdel(PENDING, key):
                continue
            promoted = AlarmEvent(**{**event.__dict__, "at": now})
            pubs: list = []
            async with self._db(None) as db:
                if await self._dedup(db, kv, promoted, pubs) is None:
                    await self._insert(db, kv, promoted, pending.get("state") or "active",
                                       pending.get("why"), first_at, pubs)
            for p in pubs:
                await realtime.publish(redis, p)
            stats["promoted"] += 1

        for key, raw in (await kv.hgetall(CLEARING)).items():
            try:
                entry = json.loads(raw)
                deadline = datetime.fromisoformat(entry["deadline"])
            except Exception:
                await kv.hdel(CLEARING, key)
                continue
            if now < deadline or not await kv.hdel(CLEARING, key):
                continue
            pubs = []
            async with self._db(None) as db:
                row = await self._open_row(db, key)
                if row is not None:
                    await self._close(db, row, datetime.fromisoformat(entry["at"]),
                                      entry.get("message"), "condition", pubs)
                    stats["cleared"] += 1
            for p in pubs:
                await realtime.publish(redis, p)

        pubs = []
        async with self._db(None) as db:
            quiet_before = now - timedelta(seconds=s.flood_quiet_s)
            floods = (await db.execute(select(ActiveAlert).where(
                ActiveAlert.source == "flood", ActiveAlert.resolved_at.is_(None),
                ActiveAlert.last_seen_at <= quiet_before).with_for_update())).scalars().all()
            for row in floods:
                await self._close(db, row, now, None, "condition", pubs)
                stats["floods_ended"] += 1

            # Correlated children: parent back (for the grace period) or gone.
            parent = ActiveAlert.__table__.alias("parent")
            grace_before = now - timedelta(seconds=s.correlation_grace_s)
            kids = (await db.execute(
                select(ActiveAlert)
                .outerjoin(parent, parent.c.id == ActiveAlert.parent_alert_id)
                .where(ActiveAlert.resolved_at.is_(None), ActiveAlert.state == "suppressed",
                       ActiveAlert.suppressed_by.like("parent:%"),
                       or_(parent.c.id.is_(None),
                           and_(parent.c.resolved_at.is_not(None),
                                parent.c.resolved_at <= grace_before)))
                .with_for_update(of=ActiveAlert))).scalars().all()
            for kid in kids:
                await self._release(db, kid, pubs)
                stats["released"] += 1

            # Rule-suppressed: the rule was deleted, disabled or has expired.
            live = {r.id for r in self.rules if r.in_force(now) and r.action == "suppress"}
            rows = (await db.execute(select(ActiveAlert).where(
                ActiveAlert.resolved_at.is_(None), ActiveAlert.state == "suppressed",
                ActiveAlert.suppressed_by.like("rule:%")).with_for_update())).scalars().all()
            for r in rows:
                try:
                    rid = int(r.suppressed_by.split(":", 1)[1])
                except ValueError:
                    rid = None
                if rid not in live:
                    await self._release(db, r, pubs)
                    stats["released"] += 1

            # Maintenance windows (K3) that have ended.
            rows = (await db.execute(select(ActiveAlert).where(
                ActiveAlert.resolved_at.is_(None), ActiveAlert.state == "suppressed",
                ActiveAlert.suppressed_by.like("window%")).with_for_update())).scalars().all()
            for r in rows:
                if r.device_id is None or not await is_suppressed(r.device_id, _component_of_row(r), now):
                    await self._release(db, r, pubs)
                    stats["released"] += 1

            # Windows that have just started hide what is already open on
            # their devices. Only at the start: someone who unsuppresses an
            # alarm by hand during the window is not overruled every sweep.
            stats["window_hidden"] = await self._window_starts(db, kv, now, pubs)
        for p in pubs:
            await realtime.publish(redis, p)
        _ = SuppressionRule  # imported for the mapper registry in workers
        return stats

    async def _window_starts(self, db, kv, now, pubs) -> int:
        from app.maintenance import service as maint
        from app.models.active_alert import ActiveAlert
        covered = await maint.covered_devices(now)
        active = {o.id: o for occs in covered.values() for o in occs}
        raw = await kv.get(MAINT_ACTIVE)
        if raw is None:
            # First sweep after a (re)start: remember, don't replay.
            await kv.set(MAINT_ACTIVE, json.dumps(sorted(active)))
            return 0
        before = set(json.loads(raw))
        started = set(active) - before
        ended = before - set(active)
        if not started and not ended:
            return 0
        await kv.set(MAINT_ACTIVE, json.dumps(sorted(active)))
        hidden = 0
        for occ_id in started:
            o = active[occ_id]
            devices = sorted(d for d, occs in covered.items() if o in occs)
            pubs.append(realtime.MaintenanceEvent(change="started", window_id=o.window_id,
                                                  name=o.name, device_ids=devices))
            log.info("maintenance started: %s (%d devices)", o.name, len(devices))
            if not o.suppress_alarms or not devices:
                continue
            tag = f"window:{o.window_id}" if o.window_id is not None else f"window:occ{o.id}"
            rows = (await db.execute(select(ActiveAlert).where(
                ActiveAlert.resolved_at.is_(None), ActiveAlert.state == "active",
                ActiveAlert.device_id.in_(devices)).with_for_update())).scalars().all()
            for r in rows:
                if r.source == "flood" or not o.hits(_component_of_row(r)):
                    continue
                r.state, r.suppressed_by = "suppressed", tag
                pubs.append(_update_event(r))
                hidden += 1
        for occ_id in ended:
            pubs.append(realtime.MaintenanceEvent(change="ended"))
        return hidden

    async def pending_events(self, redis=None, source: str | None = None) -> list[AlarmEvent]:
        """Raises still on hold (threshold engine restart rebuild)."""
        out = []
        for raw in (await self.kv(redis).hgetall(PENDING)).values():
            try:
                ev = AlarmEvent.from_dict(json.loads(raw)["event"])
            except Exception:
                continue
            if source is None or ev.source == source:
                out.append(ev)
        return out


_METRIC_COMPONENT = {
    "ping_rtt_ms": "availability", "ping_loss_pct": "availability",
    "cpu_utilization": "system", "memory_utilization": "system", "cpu_load": "system",
}


def _component_for(source: str, labels: dict, metric_name: str | None) -> str | None:
    """The collection component an alarm belongs to, for component-only
    maintenance windows. None: device-wide (hidden only by whole-device windows)."""
    if source == "availability":
        return "availability"
    if "interface" in labels or source == "link":
        return "interfaces"
    if "mount" in labels:
        return "storage"
    return _METRIC_COMPONENT.get(metric_name or "")


def _component(event: AlarmEvent) -> str | None:
    return _component_for(event.source, event.labels or {}, event.metric_name)


def _component_of_row(row) -> str | None:
    return _component_for(row.source, row.labels or {}, row.metric_name)


def _update_event(row) -> realtime.AlarmUpdate:
    return realtime.AlarmUpdate(
        alert_id=row.id, device_id=row.device_id, severity=row.severity, state=row.state,
        count=row.count or 1, message=row.message, last_seen_at=row.last_seen_at,
        resolved_at=row.resolved_at, suppressed_by=row.suppressed_by,
        parent_alert_id=row.parent_alert_id, acknowledged=row.acknowledged_at is not None)


async def _load_scopes(session) -> dict:
    """Group and branch chain of every device, for rule scopes."""
    from app.collection.policy import DeviceScope
    from app.core.access import load_membership
    from app.models.device import Device
    from app.models.subnet_group import SubnetBranch, SubnetBranchDevice
    membership = await load_membership(session)
    group_of = {d: g for g, members in membership.items() for d in members}
    branch_parent = dict((await session.execute(select(SubnetBranch.id, SubnetBranch.parent_id))).all())
    branch_of = {(g, d): b for g, d, b in (await session.execute(
        select(SubnetBranchDevice.group_id, SubnetBranchDevice.device_id,
               SubnetBranchDevice.branch_id))).all()}
    crit = dict((await session.execute(select(Device.id, Device.is_critical))).all())
    out = {}
    for dev_id, is_crit in crit.items():
        gid = group_of.get(dev_id)
        chain: list[int] = []
        b = branch_of.get((gid, dev_id)) if gid is not None else None
        while b is not None and b not in chain:
            chain.append(b)
            b = branch_parent.get(b)
        out[dev_id] = DeviceScope(device_id=dev_id, group_id=gid, branch_chain=tuple(chain),
                                  is_critical=bool(is_crit))
    return out


async def notify_config_changed(redis_url: str | None = None) -> None:
    """Called by the API after a settings, rule or threshold write: bump the
    version every process checks, and announce it on `alarm_config`."""
    import redis.asyncio as aioredis
    from app.core.config import settings as app_settings
    try:
        client = aioredis.from_url(redis_url or app_settings.REDIS_URL)
        try:
            await client.incr(CONFIG_VERSION)
            await client.publish(CONFIG_CHANNEL, json.dumps({"type": "alarm_config"}))
        finally:
            await client.aclose()
    except Exception as e:
        log.warning("alarms: could not announce a config change (%r)", e)
    get_pipeline().invalidate()


_PIPELINE: Pipeline | None = None


def get_pipeline() -> Pipeline:
    global _PIPELINE
    if _PIPELINE is None:
        _PIPELINE = Pipeline()
    return _PIPELINE


def set_pipeline(p: Pipeline | None) -> None:
    """Replace the process-wide pipeline (tests)."""
    global _PIPELINE
    _PIPELINE = p

"""The threshold engine (Task 2.2): poll results in, alarms out through K1.

Called by the scheduler with the metric rows of every finished system,
interfaces, storage and availability job. For each object (device, metric,
label set) it keeps the current severity, moves it with the profile's set
and reset points (app/alarms/thresholds.py) and reports only the changes:

    none -> S          raise_alarm(S)
    S -> T             raise_alarm(T), same dedup key: one alarm, new severity
    S -> none          clear_alarm(reset message)

Interface rates are worked out here, at poll time, from the previous
counter sample, with the same wrap, reset and gap rules as the rollups
(app/metrics/rates.py). The first sample after a restart has no rate; that
is not an alarm.

State lives in memory (the poller is a singleton) and is rebuilt on start
from the open threshold alarms and the raises still on hold, so a restart
neither raises again nor forgets what is open.
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict
from datetime import datetime, timezone

from sqlalchemy import select

from app.alarms import thresholds as th
from app.alarms.catalog import CATALOG
from app.alarms.contract import AlarmEvent, Severity, clear_alarm, label_hash, raise_alarm
from app.alarms.pipeline import CONFIG_VERSION, get_pipeline
from app.collection.policy import DeviceScope
from app.metrics.rates import counter_rate
from app.metrics.tiers import BYTE_COUNTERS, COUNTER_RATES, UTILISATION

log = logging.getLogger("alarms")

SOURCE = "threshold"
RELOAD_SECONDS = 300
VERSION_CHECK_SECONDS = 5
# Two counter samples further apart than this straddle an outage; the
# slowest interface schedule in use is 15 minutes.
RATE_GAP_SECONDS = 1800


def dedup_key_for(device_id: int, metric: str, labels: dict) -> str:
    """One alarm per object and metric, whichever profile is in force."""
    return AlarmEvent(source=SOURCE, device_id=device_id, severity=Severity.WARNING, message="",
                      at=datetime.now(timezone.utc), rule_ref=metric, labels=labels).dedup_key


class ThresholdEvaluator:
    def __init__(self, session_factory=None, mono=time.monotonic):
        if session_factory is None:
            from app.core.database import AsyncSessionLocal
            session_factory = AsyncSessionLocal
        self.session_factory = session_factory
        self.mono = mono
        self.index = th.ThresholdIndex()
        self.scopes: dict[int, DeviceScope] = {}
        self.devices: dict[int, dict] = {}
        self.state: dict[tuple[int, str, str], str] = {}
        self.labels: dict[tuple[int, str, str], dict] = {}
        self.prev: dict[tuple[int, str, str], tuple[float, datetime]] = {}
        self.speed: dict[tuple[int, str], float] = {}
        self._loaded: float | None = None
        self._checked: float | None = None
        self._version: str | None = None
        self._rebuilt = False

    # ── configuration ──

    async def reload(self, redis=None) -> None:
        from app.alarms.pipeline import _load_scopes
        from app.core.access import load_membership
        from app.models.device import Device
        from app.models.subnet_group import SubnetGroup
        from app.models.threshold import ThresholdBinding, ThresholdProfile
        async with self.session_factory() as s:
            profiles = (await s.execute(select(ThresholdProfile))).scalars().all()
            bindings = (await s.execute(select(ThresholdBinding))).scalars().all()
            self.index = th.ThresholdIndex.build(
                [th.BindingDef.from_row(b) for b in bindings],
                [th.ProfileDef.from_row(p) for p in profiles])
            self.scopes = await _load_scopes(s)
            groups = dict((await s.execute(select(SubnetGroup.id, SubnetGroup.name))).all())
            membership = await load_membership(s)
            group_of = {d: groups.get(g) for g, members in membership.items() for d in members}
            self.devices = {
                d.id: {"label": d.label, "ip": d.ip_address, "location": d.location,
                       "group": group_of.get(d.id)}
                for d in (await s.execute(select(Device))).scalars().all()
            }
        self._version = await get_pipeline().kv(redis).get(CONFIG_VERSION)
        self._loaded = self._checked = self.mono()

    async def _maybe_reload(self, redis) -> None:
        now = self.mono()
        if self._loaded is None or now - self._loaded >= RELOAD_SECONDS:
            await self.reload(redis)
            return
        if self._checked is not None and now - self._checked < VERSION_CHECK_SECONDS:
            return
        self._checked = now
        if await get_pipeline().kv(redis).get(CONFIG_VERSION) != self._version:
            await self.reload(redis)

    async def rebuild_state(self, redis=None) -> int:
        """What is open (or on hold) now, so a restart resumes, not repeats."""
        from app.models.active_alert import ActiveAlert
        self.state.clear()
        async with self.session_factory() as s:
            rows = (await s.execute(select(ActiveAlert).where(
                ActiveAlert.source == SOURCE, ActiveAlert.resolved_at.is_(None)))).scalars().all()
        for r in rows:
            if r.device_id is None or not r.metric_name:
                continue
            key = (r.device_id, r.metric_name, label_hash(r.labels or {}))
            self.state[key] = r.severity
            self.labels[key] = dict(r.labels or {})
        for ev in await get_pipeline().pending_events(redis, SOURCE):
            if ev.device_id is None or not ev.metric_name:
                continue
            key = (ev.device_id, ev.metric_name, label_hash(ev.labels))
            self.state[key] = ev.severity.value
            self.labels[key] = dict(ev.labels)
        self._rebuilt = True
        return len(self.state)

    # ── samples ──

    def samples(self, metrics: list[dict]) -> list[tuple[int, str, dict, float, datetime]]:
        """(device, metric, labels, value, at) for every catalog metric in
        the batch, including the rates and utilisation worked out live."""
        out = []
        rates: dict[tuple[int, str], dict] = defaultdict(dict)
        for m in metrics:
            dev, name, value = m["device_id"], m["metric_name"], m["metric_value"]
            if value is None:
                continue
            labels = m.get("labels") or {}
            lh = m.get("label_hash") or label_hash(labels)
            at = m.get("timestamp") or datetime.now(timezone.utc)
            if name == "if_speed_bps":
                self.speed[(dev, lh)] = float(value)
                continue
            if name in COUNTER_RATES:
                key = (dev, name, lh)
                prev = self.prev.get(key)
                self.prev[key] = (float(value), at)
                if prev is None:
                    continue
                rate = counter_rate(float(value), prev[0], (at - prev[1]).total_seconds(),
                                    is_bytes=name in BYTE_COUNTERS, gap=RATE_GAP_SECONDS)
                if rate is None:
                    continue
                rate_name = COUNTER_RATES[name]
                out.append((dev, rate_name, labels, rate, at))
                rates[(dev, lh)][rate_name] = (rate, labels, at)
                continue
            if name in CATALOG:
                out.append((dev, name, labels, float(value), at))
        for (dev, lh), by_name in rates.items():
            speed = self.speed.get((dev, lh))
            if not speed or speed <= 0:
                continue
            for rate_name, util_name in UTILISATION.items():
                if rate_name in by_name:
                    rate, labels, at = by_name[rate_name]
                    out.append((dev, util_name, labels, min(rate / speed * 100.0, 100.0), at))
        return out

    # ── evaluation ──

    async def __call__(self, metrics: list[dict], device_map=None, redis=None) -> int:
        """Evaluate one batch. Returns how many alarm changes it reported."""
        if not metrics:
            return 0
        await self._maybe_reload(redis)
        if not self._rebuilt:
            await self.rebuild_state(redis)
        samples = self.samples(metrics)
        wanted = self.index.metrics | {k[1] for k in self.state}
        changes = 0
        for dev, metric, labels, value, at in samples:
            if metric not in wanted:
                continue
            try:
                changes += await self.evaluate_one(dev, metric, labels, value, at, redis)
            except Exception as e:
                log.error("threshold: evaluating %s on device %s failed: %r", metric, dev, e)
        return changes

    def effective(self, device_id: int, metric: str, labels: dict) -> th.Effective:
        scope = self.scopes.get(device_id) or DeviceScope(device_id=device_id)
        kind = CATALOG[metric].label_kind if metric in CATALOG else None
        target = labels.get(kind) if kind in ("interface", "mount") else None
        return th.resolve(self.index, scope, metric, target)

    async def evaluate_one(self, dev: int, metric: str, labels: dict, value: float,
                           at: datetime, redis=None) -> int:
        key = (dev, metric, label_hash(labels))
        current = self.state.get(key)
        eff = self.effective(dev, metric, labels)
        info = self.devices.get(dev) or {"label": f"device #{dev}", "ip": None}
        dedup = dedup_key_for(dev, metric, labels)

        if not eff.active:
            if current is None:
                return 0
            # The object stopped being watched (Don't alarm, profile off,
            # binding removed): close what was open.
            self.state.pop(key, None)
            await clear_alarm(dedup, at, f"{CATALOG[metric].label if metric in CATALOG else metric} "
                              f"on {info['label']}{th._object(labels)} is no longer monitored",
                              redis=redis)
            return 1

        profile = eff.profile
        new = th.next_state(profile, current, value)
        if new == current:
            return 0
        level = profile.level(new) or profile.level(current)
        values = th.message_values(metric=metric, value=value, level=level, severity=new,
                                   device=info["label"], ip=info.get("ip"), labels=labels,
                                   group=info.get("group"), location=info.get("location"))
        if new is None:
            self.state.pop(key, None)
            await clear_alarm(dedup, at, th.reset_message(profile, values, labels), redis=redis)
            return 1
        self.state[key] = new
        self.labels[key] = dict(labels)
        await raise_alarm(AlarmEvent(
            source=SOURCE, device_id=dev, severity=Severity.parse(new),
            message=th.set_message(profile, Severity.parse(new).label, values, labels),
            at=at, rule_ref=metric, labels=labels, metric_name=metric, value=value,
            dedup_key=dedup), redis=redis)
        return 1


def simulate(profile: th.ProfileDef, points: list[tuple[datetime, float]]) -> list[dict]:
    """Where a profile would have raised, changed and cleared over a series
    (POST /thresholds/preview). Holds are not applied."""
    events = []
    state = None
    for at, value in points:
        new = th.next_state(profile, state, value)
        if new != state:
            events.append({"at": at, "value": value, "from": state, "to": new,
                           "kind": "set" if state is None else ("reset" if new is None else "change")})
            state = new
    return events

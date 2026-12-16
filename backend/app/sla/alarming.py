"""Raising and clearing SLA alarms through K1 on state changes only (3.2, 3.3).

An evaluator reports every standing on every run; this turns that into the
few transitions worth an alarm. It compares with what is already open (the
alarm table is the memory, so a restart raises nothing twice), raises when a
standing gets worse or better but still bad, and clears when it is fine
again or no longer evaluated at all.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select

from app.alarms.contract import AlarmEvent, Severity, clear_alarm, raise_alarm
from app.core import realtime


@dataclass
class Wanted:
    device_id: int | None
    rule_ref: str
    labels: dict
    severity: Severity | None          # None: should not be alarmed
    message: str
    clear_message: str
    metric_name: str | None = None
    value: float | None = None
    state: str = "ok"
    kind: str = "sla"
    ref_id: int = 0
    target: str = ""

    def event(self, source: str, at: datetime) -> AlarmEvent:
        return AlarmEvent(source=source, device_id=self.device_id,
                          severity=self.severity or Severity.WARNING, message=self.message,
                          at=at, rule_ref=self.rule_ref, labels=self.labels,
                          metric_name=self.metric_name, value=self.value)


async def open_alarms(session, source: str) -> dict[str, str]:
    """dedup key -> severity of every open alarm of `source` (incl. suppressed)."""
    from app.models.active_alert import ActiveAlert
    rows = (await session.execute(select(ActiveAlert.dedup_key, ActiveAlert.severity).where(
        ActiveAlert.source == source, ActiveAlert.resolved_at.is_(None)))).all()
    return {k: s for k, s in rows if k}


async def sync(source: str, wanted: list[Wanted], open_now: dict[str, str], at: datetime,
               *, owned=lambda key: True, redis=None, stale_message: str = "No longer evaluated"
               ) -> dict:
    """Make the open alarms of `source` match `wanted`. `owned(key)` limits the
    stale-alarm sweep to keys this caller is responsible for."""
    stats = {"raised": 0, "cleared": 0}
    seen = set()
    for w in wanted:
        ev = w.event(source, at)
        key = ev.dedup_key
        seen.add(key)
        current = open_now.get(key)
        if w.severity is not None:
            if current != w.severity.value:
                await raise_alarm(ev, redis=redis)
                stats["raised"] += 1
                await realtime.publish(redis, realtime.SlaEvent(
                    kind=w.kind, ref_id=w.ref_id, device_id=w.device_id, target=w.target,
                    state=w.state))
        elif current is not None:
            await clear_alarm(key, at, w.clear_message, redis=redis)
            stats["cleared"] += 1
            await realtime.publish(redis, realtime.SlaEvent(
                kind=w.kind, ref_id=w.ref_id, device_id=w.device_id, target=w.target,
                state=w.state))
    for key in open_now:
        if key not in seen and owned(key):
            await clear_alarm(key, at, stale_message, redis=redis)
            stats["cleared"] += 1
    return stats

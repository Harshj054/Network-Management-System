"""Storing third-party events and turning them into alarms (Task 4.3).

`ingest()` is shared by the REST endpoint and the API poller:

1. normalise each item with the source's JSONPath mapping;
2. classify it (severity, category, alarm / store / drop);
3. find the device by id, IP or name;
4. raise through K1 (source "event", one alarm per source and fingerprint,
   repeats folded) — or clear it when the item says resolved. K1 writes in
   the caller's session, so the alarm, its category and the event commit
   together (and a repeat in the same batch does not wait on itself);
5. append it to `events` (append-only, apart from the alarms) and publish
   it on K4. Dropped items are counted, not stored: that is the filter.
"""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select, text

from app.alarms.contract import AlarmEvent, clear_alarm, make_dedup_key, raise_alarm
from app.core import realtime
from app.events.classify import RuleDef, classify, fingerprint, normalise

log = logging.getLogger("nms.events")

SOURCE = "event"
MAX_BATCH = 500


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_api_key() -> tuple[str, str, str]:
    """(key, sha256, display prefix). Only the hash is stored."""
    import secrets
    key = "nmsev_" + secrets.token_urlsafe(32)
    return key, hash_key(key), key[:12]


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def load_rules(session) -> list[RuleDef]:
    from app.models.event import ClassificationRule
    rows = (await session.execute(select(ClassificationRule).where(
        ClassificationRule.enabled.is_(True)).order_by(
        ClassificationRule.priority, ClassificationRule.id))).scalars().all()
    out = []
    for r in rows:
        try:
            out.append(RuleDef.of(r))
        except ValueError:
            log.warning("classification rule %s has a bad pattern; skipped", r.id)
    return out


class DeviceFinder:
    def __init__(self, session):
        self.session = session
        self.by_ip: dict | None = None
        self.by_name: dict = {}
        self.ids: set = set()

    async def _load(self):
        from app.models.device import Device
        rows = (await self.session.execute(select(
            Device.id, Device.ip_address, Device.hostname, Device.display_name))).all()
        self.by_ip = {ip: i for i, ip, _h, _d in rows if ip}
        for i, _ip, h, d in rows:
            for n in (h, d):
                if n:
                    self.by_name.setdefault(n.lower(), i)
                    self.by_name.setdefault(n.lower().split(".")[0], i)
        self.ids = {i for i, *_ in rows}

    async def find(self, n) -> int | None:
        if self.by_ip is None:
            await self._load()
        if n.device_id is not None and n.device_id in self.ids:
            return n.device_id
        for cand in (n.ip, n.host):
            if cand and cand in self.by_ip:
                return self.by_ip[cand]
        if n.host:
            h = n.host.lower()
            return self.by_name.get(h) or self.by_name.get(h.split(".")[0])
        return None


@dataclass
class Result:
    received: int = 0
    alarmed: int = 0
    cleared: int = 0
    stored: int = 0
    dropped: int = 0
    duplicates: int = 0

    def as_dict(self) -> dict:
        return dict(self.__dict__)


async def _seen(session, source_id: int, items: list) -> set:
    """(fingerprint, status, message) already latest for this source: a poll
    that returns the same open problem again is not a new event."""
    fps = list({f for f, *_ in items})
    if not fps:
        return set()
    rows = (await session.execute(text("""
        SELECT DISTINCT ON (payload->>'_fingerprint') payload->>'_fingerprint', status, message
        FROM events WHERE source_id = :s AND payload->>'_fingerprint' = ANY(:f)
        ORDER BY payload->>'_fingerprint', id DESC"""), {"s": source_id, "f": fps})).all()
    return {(f, st, m) for f, st, m in rows}


async def ingest(session, source, items: list, *, redis=None, dedupe: bool = False,
                 at: datetime | None = None) -> Result:
    """Process a batch from one source. The caller commits."""
    from app.models.event import Event
    at = at or utcnow()
    res = Result()
    rules = await load_rules(session)
    finder = DeviceFinder(session)
    normalised = []
    for item in items[:MAX_BATCH]:
        n = normalise(item, source.mapping)
        normalised.append((fingerprint(n), n.status, n.message, n))
    res.received = len(normalised)
    seen = await _seen(session, source.id, normalised) if dedupe else set()
    for fp, status, message, n in normalised:
        if dedupe:
            if (fp, status, message) in seen:
                res.duplicates += 1
                continue
            seen.add((fp, status, message))
        verdict = classify(n, rules, source.id, source.default_category)
        if verdict.action == "drop":
            res.dropped += 1
            continue
        device_id = await finder.find(n)
        labels = {"key": fp}
        rule_ref = f"src:{source.id}"
        dedup = make_dedup_key(SOURCE, device_id, rule_ref, labels)
        alert_id = None
        action = "stored"
        if n.status == "resolved":
            out = await clear_alarm(dedup, at, f"[{source.name}] {n.message}"[:1000],
                                    session=session, redis=redis)
            if out.action == "cleared":
                action, alert_id = "cleared", out.alert_id
                res.cleared += 1
                # A recovery belongs to the category of the problem it ends.
                from app.models.active_alert import ActiveAlert
                cleared = await session.get(ActiveAlert, alert_id) if alert_id else None
                if cleared is not None and cleared.category:
                    verdict.category = cleared.category
        elif verdict.action == "alarm" and verdict.severity.is_alarm:
            host = "" if device_id is not None or not n.host else f" ({n.host})"
            out = await raise_alarm(AlarmEvent(
                source=SOURCE, device_id=device_id, severity=verdict.severity,
                message=f"[{source.name}] {n.message}{host}"[:2000], at=at, rule_ref=rule_ref,
                labels=labels, dedup_key=dedup), session=session, redis=redis)
            if out.alert_id is not None:
                alert_id = out.alert_id
            action = "alarm"
            res.alarmed += 1
            await _tag_category(session, alert_id, verdict.category)
        if action == "stored":
            res.stored += 1
        payload = dict(n.payload)
        payload["_fingerprint"] = fp
        ev = Event(source_id=source.id, source_name=source.name, received_at=at,
                   occurred_at=n.occurred_at, external_id=n.external_id, device_id=device_id,
                   host=n.host or n.ip, raw_severity=n.raw_severity,
                   severity=verdict.severity.value, category=verdict.category,
                   status=n.status, message=n.message,
                   payload=json.loads(json.dumps(payload, default=str)),
                   classification_rule_id=verdict.rule_id, action=action, alert_id=alert_id)
        session.add(ev)
        await session.flush()
        await realtime.publish(redis, realtime.EventIngested(
            event_id=ev.id, source_name=source.name, severity=ev.severity,
            category=ev.category, action=action, message=ev.message[:300],
            device_id=device_id, received_at=at))
    source.last_event_at = at if res.received else source.last_event_at
    return res


async def _tag_category(session, alert_id: int | None, category: str) -> None:
    """Record the event category on the alarm, for the workflow's
    assignment rules (Task 4.4) and the Alerts filters."""
    if alert_id is None:
        return
    await session.execute(text(
        "UPDATE active_alerts SET category = :c WHERE id = :i AND category IS NULL"),
        {"c": category, "i": alert_id})


async def purge(session, days: int) -> int:
    from app.models.event import Event
    cutoff = utcnow().timestamp() - days * 86400
    r = await session.execute(Event.__table__.delete().where(
        Event.received_at < func.to_timestamp(cutoff)))
    return r.rowcount or 0

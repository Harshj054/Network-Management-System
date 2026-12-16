"""Alarm workflow (Task 4.4, RFP #16, #11 designated person).

Every new alarm is enriched once, as soon as K4 announces it (and by a
sweep that catches anything missed):

* **impact** — from the first matching assignment rule, else High for a
  critical device and Medium otherwise;
* **assignment** — the first enabled assignment rule (by priority) whose
  scope, severities, sources and categories match sets the team and/or
  person;
* **deadlines** — the deadline policy for (severity, impact) gives the
  response deadline (acknowledge by) and the resolution deadline (`due_at`);
* **stakeholders** — matching stakeholder rules are recorded on the alarm's
  activity as who should be told. Nothing is sent: delivery is Task 5.1.

The sweep also flags alarms whose response or resolution deadline passed
and records resolution. The lifecycle is new → acknowledged → assigned →
resolved (`ActiveAlert.lifecycle`); operators move it from the Alerts page.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, exists, select

from app.core import realtime

log = logging.getLogger("nms.workflow")

SYSTEM = "system"
# The defaults the migration seeds (minutes): response, resolution.
DEFAULT_DEADLINES = {
    (sev, imp): (resp * f, res * f)
    for sev, (resp, res) in {"critical": (15, 240), "major": (30, 480), "minor": (120, 1440),
                             "warning": (240, 2880)}.items()
    for imp, f in {"high": 1, "medium": 2, "low": 4}.items()
}
BATCH = 500
RESOLVED_LOOKBACK = timedelta(days=1)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _in_scope(rule, alert, scopes) -> bool:
    t = rule.scope_type
    if t == "all":
        return True
    sc = scopes.get(alert.device_id) if alert.device_id is not None else None
    if sc is None:
        return False
    return ((t == "critical" and sc.is_critical) or (t == "device" and alert.device_id == rule.scope_id)
            or (t == "group" and sc.group_id == rule.scope_id)
            or (t == "branch" and rule.scope_id in sc.branch_chain))


def matches(rule, alert, scopes) -> bool:
    if not rule.enabled or not _in_scope(rule, alert, scopes):
        return False
    if rule.severities and alert.severity not in rule.severities:
        return False
    if rule.sources and alert.source not in rule.sources:
        return False
    cats = getattr(rule, "categories", None)
    if cats and (alert.category or "other") not in cats:
        return False
    return True


@dataclass
class Config:
    assignment: list
    stakeholders: list
    deadlines: dict          # (severity, impact) -> (response_min, resolution_min)
    scopes: dict
    members: dict            # team_id -> [user_id]

    @classmethod
    async def load(cls, session) -> "Config":
        from app.alarms.pipeline import _load_scopes
        from app.models.workflow import (
            AssignmentRule, DeadlinePolicy, StakeholderRule, Team, TeamMember,
        )
        assignment = (await session.execute(select(AssignmentRule).where(
            AssignmentRule.enabled.is_(True)).order_by(
            AssignmentRule.priority, AssignmentRule.id))).scalars().all()
        stakeholders = (await session.execute(select(StakeholderRule).where(
            StakeholderRule.enabled.is_(True)).order_by(StakeholderRule.id))).scalars().all()
        deadlines = {(p.severity, p.impact): (p.response_minutes, p.resolution_minutes)
                     for p in (await session.execute(select(DeadlinePolicy))).scalars().all()}
        members: dict[int, list[int]] = {}
        for tid, uid in (await session.execute(select(TeamMember.team_id, TeamMember.user_id)
                                               .join(Team, Team.id == TeamMember.team_id)
                                               .where(Team.enabled.is_(True)))).all():
            members.setdefault(tid, []).append(uid)
        return cls(list(assignment), list(stakeholders), deadlines,
                   await _load_scopes(session), members)


def default_impact(alert, scopes) -> str:
    sc = scopes.get(alert.device_id) if alert.device_id is not None else None
    return "high" if (sc is not None and sc.is_critical) else "medium"


def deadlines_for(cfg: Config, alert, base: datetime) -> tuple[datetime | None, datetime | None]:
    p = cfg.deadlines.get((alert.severity, alert.impact or "medium"))
    if p is None:
        return None, None
    return base + timedelta(minutes=p[0]), base + timedelta(minutes=p[1])


def stakeholders_for(cfg: Config, alert, event: str) -> dict | None:
    rules = [r for r in cfg.stakeholders
             if event in (r.on_events or []) and matches(r, alert, cfg.scopes)]
    if not rules:
        return None
    users, teams = set(), set()
    for r in rules:
        if r.user_id:
            users.add(r.user_id)
        if r.team_id:
            teams.add(r.team_id)
            users.update(cfg.members.get(r.team_id, []))
    return {"event": event, "rules": [r.id for r in rules], "teams": sorted(teams),
            "users": sorted(users), "delivery": "not sent (notification delivery is Task 5.1)"}


async def add_activity(session, alert_id: int, kind: str, *, at: datetime | None = None,
                       user=None, note: str | None = None, detail: dict | None = None):
    from app.models.workflow import AlarmActivity
    row = AlarmActivity(alert_id=alert_id, at=at or utcnow(),
                        actor_user_id=getattr(user, "id", None),
                        actor=getattr(user, "username", None) or SYSTEM, kind=kind, note=note,
                        detail=json.loads(json.dumps(detail or {}, default=str)))
    session.add(row)
    return row


async def _record_stakeholders(session, cfg, alert, event, at):
    who = stakeholders_for(cfg, alert, event)
    if who:
        await add_activity(session, alert.id, "stakeholders", at=at, detail=who)


async def enrich(session, alert, cfg: Config, *, at: datetime | None = None) -> bool:
    """Assign, set impact and deadlines, record stakeholders. Once per alarm."""
    if alert.workflow_at is not None:
        return False
    at = at or utcnow()
    rule = next((r for r in cfg.assignment if matches(r, alert, cfg.scopes)), None)
    alert.impact = alert.impact or (rule.set_impact if rule and rule.set_impact else None) \
        or default_impact(alert, cfg.scopes)
    base = alert.triggered_at or at
    alert.response_due_at, alert.due_at = deadlines_for(cfg, alert, base)
    alert.workflow_at = at
    await add_activity(session, alert.id, "raised", at=base, detail={
        "severity": alert.severity, "source": alert.source, "impact": alert.impact,
        "response_due_at": alert.response_due_at, "due_at": alert.due_at})
    await _record_stakeholders(session, cfg, alert, "raised", at)
    if rule is not None and alert.resolved_at is None and (
            alert.assignee_team_id is None and alert.assignee_user_id is None):
        alert.assignee_team_id, alert.assignee_user_id = rule.team_id, rule.user_id
        alert.assigned_at = at
        await add_activity(session, alert.id, "assigned", at=at, detail={
            "team_id": rule.team_id, "user_id": rule.user_id, "rule_id": rule.id,
            "rule": rule.name})
        await _record_stakeholders(session, cfg, alert, "assigned", at)
    return True


def _event(alert, change: str) -> realtime.WorkflowEvent:
    return realtime.WorkflowEvent(
        alert_id=alert.id, change=change, lifecycle=alert.lifecycle,
        assignee_team_id=alert.assignee_team_id, assignee_user_id=alert.assignee_user_id,
        due_at=alert.due_at, overdue=alert.overdue_at is not None)


async def enrich_ids(ids: list[int], *, redis=None) -> int:
    from app.core.database import AsyncSessionLocal
    from app.models.active_alert import ActiveAlert
    if not ids:
        return 0
    async with AsyncSessionLocal() as session:
        cfg = await Config.load(session)
        rows = (await session.execute(select(ActiveAlert).where(
            ActiveAlert.id.in_(ids), ActiveAlert.workflow_at.is_(None)).with_for_update(
            skip_locked=True))).scalars().all()
        done = [a for a in rows if await enrich(session, a, cfg)]
        await session.commit()
    for a in done:
        await realtime.publish(redis, _event(a, "enriched"))
    return len(done)


async def sweep(*, redis=None, at: datetime | None = None) -> dict:
    """Enrich missed alarms, flag overdue ones, record resolutions."""
    from app.core.database import AsyncSessionLocal
    from app.models.active_alert import ActiveAlert
    from app.models.workflow import AlarmActivity
    at = at or utcnow()
    stats = {"enriched": 0, "response_overdue": 0, "overdue": 0, "resolved": 0}
    pubs = []
    async with AsyncSessionLocal() as session:
        cfg = await Config.load(session)
        new = (await session.execute(select(ActiveAlert).where(
            ActiveAlert.workflow_at.is_(None)).order_by(ActiveAlert.id).limit(BATCH)
            .with_for_update(skip_locked=True))).scalars().all()
        for a in new:
            if await enrich(session, a, cfg, at=at):
                stats["enriched"] += 1
                pubs.append((a, "enriched"))

        no_resp = ~exists().where(and_(AlarmActivity.alert_id == ActiveAlert.id,
                                       AlarmActivity.kind == "response_overdue"))
        late_resp = (await session.execute(select(ActiveAlert).where(
            ActiveAlert.resolved_at.is_(None), ActiveAlert.acknowledged_at.is_(None),
            ActiveAlert.response_due_at < at, no_resp).limit(BATCH))).scalars().all()
        for a in late_resp:
            await add_activity(session, a.id, "response_overdue", at=at,
                               detail={"response_due_at": a.response_due_at})
            stats["response_overdue"] += 1
            pubs.append((a, "response_overdue"))

        late = (await session.execute(select(ActiveAlert).where(
            ActiveAlert.resolved_at.is_(None), ActiveAlert.overdue_at.is_(None),
            ActiveAlert.due_at < at).limit(BATCH))).scalars().all()
        for a in late:
            a.overdue_at = at
            await add_activity(session, a.id, "overdue", at=at, detail={"due_at": a.due_at})
            await _record_stakeholders(session, cfg, a, "overdue", at)
            stats["overdue"] += 1
            pubs.append((a, "overdue"))

        # Only alarms the workflow saw raised (it has a "raised" entry);
        # alarms from before Phase 4 have no timeline to finish.
        not_logged = ~exists().where(and_(AlarmActivity.alert_id == ActiveAlert.id,
                                          AlarmActivity.kind == "resolved"))
        was_raised = exists().where(and_(AlarmActivity.alert_id == ActiveAlert.id,
                                         AlarmActivity.kind == "raised"))
        closed = (await session.execute(select(ActiveAlert).where(
            ActiveAlert.resolved_at.isnot(None), ActiveAlert.resolved_at > at - RESOLVED_LOOKBACK,
            was_raised, not_logged).limit(BATCH))).scalars().all()
        for a in closed:
            late_by = None
            if a.due_at is not None and a.resolved_at > a.due_at:
                late_by = int((a.resolved_at - a.due_at).total_seconds())
            await add_activity(session, a.id, "resolved", at=a.resolved_at, detail={
                "reason": a.cleared_reason, "message": a.clear_message,
                "met_deadline": None if a.due_at is None else late_by is None,
                "late_by_seconds": late_by})
            await _record_stakeholders(session, cfg, a, "resolved", at)
            stats["resolved"] += 1
            pubs.append((a, "resolved"))
        await session.commit()
    for a, change in pubs:
        await realtime.publish(redis, _event(a, change))
    return stats


async def listen(redis_url: str, stop, *, redis=None) -> None:
    """Enrich each alarm as K4 announces it. The sweep is the safety net."""
    import redis.asyncio as aioredis
    sub_client = aioredis.from_url(redis_url)
    pubsub = sub_client.pubsub()
    await pubsub.subscribe(realtime.CHANNEL)
    try:
        while not stop.is_set():
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if not msg:
                continue
            try:
                data = json.loads(msg["data"])
            except (TypeError, ValueError):
                continue
            if data.get("type") == "alert" and data.get("alert_id"):
                try:
                    await enrich_ids([int(data["alert_id"])], redis=redis)
                except Exception:
                    log.exception("workflow: enriching alarm %s failed", data.get("alert_id"))
    finally:
        await pubsub.unsubscribe(realtime.CHANNEL)
        await pubsub.aclose()
        await sub_client.aclose()

"""Notification dispatcher (Task 5.1, RFP #14, #22 without email/SMS, #11).

Policies are matched against alarm *events*, read from the alarm row itself:

    raised            workflow enriched it (so team, category and impact are known)
    acknowledged      acknowledged_at
    assigned          assigned_at (with an assignee)
    response_overdue  response_due_at passed and still unacknowledged
    overdue           overdue_at
    cleared           resolved_at

Because each event is a timestamp on the row, dispatch is a pure function of
the row and the clock: the K4 listener runs it the moment an alarm changes,
and the sweep runs it over everything that changed in the last WINDOW, so a
missed pub/sub message only costs latency. Each delivery is first *claimed*
as a `notification_log` row under a unique key (policy, channel, alarm,
event, step, ref); whoever inserts it delivers it, so nothing goes twice.

Routing: a policy matches on scope, severities, sources, categories and
events, and only if its IST schedule (days and hours) covers the moment of
the event. Policies are tried by priority; `stop_on_match` ends the search.

Escalation: step 0 goes when the alarm is raised. Step k goes `delay_minutes`
after step 0 if the alarm is still open and, unless the step says `until:
cleared`, still unacknowledged. Other events use step 0's channels.

Throttling: `throttle_minutes` allows one raised-notice per device per policy
in that period; `max_per_hour` caps a policy's notices (clears excepted).
Throttled notices are logged as such.

Failed deliveries (script, trap, webhook) are retried twice, after 1 and
5 minutes. Pop-ups and audio go to each recipient's inbox and are announced
on K4 to those people only.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core import realtime
from app.notify import channels as C
from app.notify import render as R

log = logging.getLogger("nms.notify")

WINDOW = timedelta(minutes=15)
ESCALATION_LOOKBACK = timedelta(days=2)
MAX_ATTEMPTS = 3
BACKOFF = (timedelta(minutes=1), timedelta(minutes=5))
STALE_PENDING = timedelta(minutes=5)
BATCH = 500


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Cfg:
    policies: list
    channels: dict                 # id -> NotificationChannel
    scopes: dict
    members: dict                  # team_id -> [user_id]
    teams: dict                    # team_id -> name
    users: dict                    # user_id -> User (active only)
    _scope_cache: dict = field(default_factory=dict)

    @classmethod
    async def load(cls, session) -> "Cfg":
        from app.alarms.pipeline import _load_scopes
        from app.models.notification import NotificationChannel, NotificationPolicy
        from app.models.user import User
        from app.models.workflow import Team, TeamMember
        policies = (await session.execute(select(NotificationPolicy).where(
            NotificationPolicy.enabled.is_(True)).order_by(
            NotificationPolicy.priority, NotificationPolicy.id))).scalars().all()
        chans = {c.id: c for c in (await session.execute(select(NotificationChannel))).scalars()}
        teams = dict((await session.execute(select(Team.id, Team.name).where(
            Team.enabled.is_(True)))).all())
        members: dict[int, list[int]] = {}
        for tid, uid in (await session.execute(select(TeamMember.team_id, TeamMember.user_id))).all():
            if tid in teams:
                members.setdefault(tid, []).append(uid)
        users = {u.id: u for u in (await session.execute(select(User).where(
            User.is_active.is_(True)))).scalars()}
        scopes = await _load_scopes(session) if policies else {}
        return cls(list(policies), chans, scopes, members, teams, users)

    async def can_see(self, session, uid: int, device_id: int | None) -> bool:
        from app.core.access import allowed_device_ids
        user = self.users.get(uid)
        if user is None:
            return False
        if uid not in self._scope_cache:
            self._scope_cache[uid] = await allowed_device_ids(session, user)
        scope = self._scope_cache[uid]
        if scope is None:
            return True
        return device_id is not None and device_id in scope


# ── What is due ─────────────────────────────────────────────────────────────

def events_due(alert, now: datetime) -> list[tuple[str, str, datetime]]:
    """(event, ref, when) for every alarm event inside the window."""
    lo, hi = now - WINDOW, now + timedelta(seconds=5)

    def recent(t):
        return t is not None and lo < t <= hi

    out = []
    if recent(alert.workflow_at) and alert.state != "suppressed":
        out.append(("raised", "", alert.triggered_at or alert.workflow_at))
    if recent(alert.acknowledged_at):
        out.append(("acknowledged", alert.acknowledged_at.isoformat(), alert.acknowledged_at))
    if recent(alert.assigned_at) and (alert.assignee_user_id or alert.assignee_team_id):
        out.append(("assigned", alert.assigned_at.isoformat(), alert.assigned_at))
    if (recent(alert.response_due_at) and alert.response_due_at <= now
            and alert.acknowledged_at is None and alert.resolved_at is None):
        out.append(("response_overdue", "", alert.response_due_at))
    if recent(alert.overdue_at):
        out.append(("overdue", "", alert.overdue_at))
    if recent(alert.resolved_at):
        out.append(("cleared", "", alert.resolved_at))
    return out


def _policy_matches(policy, alert, cfg: Cfg, event: str, at: datetime) -> bool:
    from app.alarms.workflow import matches
    return (event in (policy.on_events or []) and matches(policy, alert, cfg.scopes)
            and R.in_schedule(policy.schedule or [], at))


def _step(policy, k: int) -> dict | None:
    steps = policy.steps or []
    return steps[k] if k < len(steps) else None


def _people(cfg: Cfg, user_ids, team_ids) -> set[int]:
    out = set(user_ids or [])
    for t in team_ids or []:
        out.update(cfg.members.get(t, []))
    return out


def recipients_for(cfg: Cfg, policy, alert, step: dict) -> set[int]:
    if step.get("user_ids") or step.get("team_ids"):
        who = _people(cfg, step.get("user_ids"), step.get("team_ids"))
    else:
        who = _people(cfg, policy.user_ids, policy.team_ids)
    if policy.notify_assignee:
        if alert.assignee_user_id:
            who.add(alert.assignee_user_id)
        if alert.assignee_team_id:
            who.update(cfg.members.get(alert.assignee_team_id, []))
    return who


# ── Claiming ────────────────────────────────────────────────────────────────

async def _throttled(session, policy, alert, event: str, step: int, now: datetime) -> str | None:
    from app.models.notification import NotificationLog as L
    if event == "raised" and step == 0 and policy.throttle_minutes and alert.device_id:
        recent = (await session.execute(select(func.count()).where(
            L.policy_id == policy.id, L.device_id == alert.device_id, L.event == "raised",
            L.step == 0, L.status == "sent", L.alert_id != alert.id,
            L.at > now - timedelta(minutes=policy.throttle_minutes)))).scalar_one()
        if recent:
            return f"device already notified in the last {policy.throttle_minutes} min"
    if event != "cleared" and policy.max_per_hour:
        n = (await session.execute(select(func.count(func.distinct(L.alert_id))).where(
            L.policy_id == policy.id, L.status == "sent",
            L.at > now - timedelta(hours=1)))).scalar_one()
        if n >= policy.max_per_hour:
            return f"policy limit of {policy.max_per_hour} alarms an hour reached"
    return None


async def _claim(session, cfg: Cfg, policy, alert, device, event: str, ref: str, step_no: int,
                 step: dict, now: datetime) -> list[int]:
    """Insert one log row per channel; return the ids this call won and must deliver."""
    from app.models.notification import NotificationLog as L
    reason = await _throttled(session, policy, alert, event, step_no, now)
    who = recipients_for(cfg, policy, alert, step)
    visible = sorted([u for u in who if await cfg.can_see(session, u, alert.device_id)])
    names = [cfg.users[u].username for u in visible if u in cfg.users]
    assignee = cfg.users.get(alert.assignee_user_id)
    ctx = R.context(alert, device, event=event, step=step_no, policy=policy.name,
                    assignee=assignee.username if assignee else None,
                    team=cfg.teams.get(alert.assignee_team_id), recipients=names)
    won = []
    for cid in step.get("channel_ids") or []:
        ch = cfg.channels.get(cid)
        if ch is None:
            continue
        kind = C.REGISTRY.get(ch.kind)
        status, error = "pending", None
        if reason:
            status, error = "throttled", reason
        elif not ch.enabled:
            status, error = "skipped", "channel disabled"
        elif kind is None or not kind.available:
            status, error = "skipped", f"{ch.kind} delivery is not available"
        elif kind.personal and not visible:
            status, error = "skipped", "no recipient can see this device"
        detail = {"context": json.loads(json.dumps(ctx, default=str)), "policy": policy.name,
                  "channel": ch.name}
        if kind is not None and kind.personal:
            detail["title"] = R.render((ch.config or {}).get("title") or R.DEFAULT_TITLE, ctx)[:200]
            detail["text"] = R.render((ch.config or {}).get("text") or R.DEFAULT_TEXT, ctx)
        if len(who) != len(visible):
            detail["not_permitted"] = sorted(who - set(visible))
        row = (await session.execute(pg_insert(L).values(
            at=now, policy_id=policy.id, channel_id=ch.id, alert_id=alert.id,
            device_id=alert.device_id, event=event, step=step_no, ref=ref, kind=ch.kind,
            status=status, attempts=0, recipients=visible, detail=detail, error=error,
        ).on_conflict_do_nothing(index_elements=["policy_id", "channel_id", "alert_id", "event",
                                                 "step", "ref"]).returning(L.id))).scalar()
        if row is not None and status == "pending":
            won.append(row)
    return won


async def _escalations(session, cfg: Cfg, alert, device, now: datetime) -> list[int]:
    from app.models.notification import NotificationLog as L
    if alert.resolved_at is not None:
        return []
    firsts = dict((await session.execute(select(L.policy_id, func.min(L.at)).where(
        L.alert_id == alert.id, L.event == "raised", L.step == 0,
        L.status.in_(("sent", "failed", "pending"))).group_by(L.policy_id))).all())
    won = []
    for policy in cfg.policies:
        if policy.id not in firsts:
            continue
        for k in range(1, len(policy.steps or [])):
            step = policy.steps[k]
            due = firsts[policy.id] + timedelta(minutes=int(step.get("delay_minutes") or 0))
            if due > now:
                break
            if step.get("until", "acknowledged") == "acknowledged" and alert.acknowledged_at:
                break
            if not R.in_schedule(policy.schedule or [], due):
                continue
            won += await _claim(session, cfg, policy, alert, device, "raised", "", k, step, now)
    return won


async def plan_alert(session, cfg: Cfg, alert, now: datetime) -> list[int]:
    from app.models.device import Device
    if not cfg.policies:
        return []
    device = await session.get(Device, alert.device_id) if alert.device_id else None
    won = []
    for event, ref, at in events_due(alert, now):
        for policy in cfg.policies:
            if not _policy_matches(policy, alert, cfg, event, at):
                continue
            step = _step(policy, 0)
            if step is not None:
                won += await _claim(session, cfg, policy, alert, device, event, ref, 0, step, now)
            if policy.stop_on_match:
                break
    won += await _escalations(session, cfg, alert, device, now)
    return won


# ── Delivering ──────────────────────────────────────────────────────────────

async def _personal(session, row, ch, redis_events: list) -> dict:
    from app.models.notification import NotificationInbox, NotificationPreference
    ctx = row.detail.get("context", {})
    sev = ctx.get("severity") or "warning"
    title, text = row.detail.get("title") or "", row.detail.get("text") or ""
    delivered, muted = [], []
    prefs = {}
    if ch.kind == "audio" and row.recipients:
        prefs = {p.user_id: p for p in (await session.execute(select(NotificationPreference).where(
            NotificationPreference.user_id.in_(row.recipients)))).scalars()}
    for uid in row.recipients or []:
        sound = None
        if ch.kind == "audio":
            p = prefs.get(uid)
            conf = {**C.DEFAULT_AUDIO.get(sev, C.DEFAULT_AUDIO["warning"]),
                    **((p.audio or {}).get(sev, {}) if p else {})}
            if (p and p.muted) or not conf.get("enabled", True):
                muted.append(uid)
                continue
            sound = conf.get("sound") if conf.get("sound") in C.SOUNDS else "beep"
        session.add(NotificationInbox(user_id=uid, log_id=row.id, alert_id=row.alert_id,
                                      kind=ch.kind, severity=sev, title=title[:200],
                                      message=text or title, sound=sound))
        delivered.append(uid)
    if delivered:
        redis_events.append(realtime.NotificationEvent(
            user_ids=delivered, kind=ch.kind, severity=sev, alert_id=row.alert_id,
            device_id=ctx.get("device_id")))
    return {"delivered_to": delivered, "muted": muted}


async def deliver(log_ids: list[int], *, redis=None) -> dict:
    from app.core.database import AsyncSessionLocal
    from app.core.security import decrypt_value
    from app.models.notification import NotificationChannel, NotificationLog as L
    stats = {"sent": 0, "failed": 0}
    for lid in log_ids:
        pubs: list = []
        async with AsyncSessionLocal() as session:
            row = await session.get(L, lid)
            ch = await session.get(NotificationChannel, row.channel_id) if row else None
            if row is None or row.status not in ("pending", "failed"):
                continue
            row.attempts += 1
            kind = C.REGISTRY.get(ch.kind) if ch else None
            try:
                if ch is None or kind is None or not kind.available:
                    raise C.DeliveryError("channel no longer exists or is not available")
                if kind.personal:
                    result = await _personal(session, row, ch, pubs)
                else:
                    secret = decrypt_value(ch.secret_encrypted) if ch.secret_encrypted else None
                    result = await kind.deliver(ch.config or {}, secret,
                                                row.detail.get("context", {}), row.recipients)
                row.status, row.error, row.next_try_at = "sent", None, None
                row.detail = {**row.detail, "result": result}
                stats["sent"] += 1
            except Exception as e:   # noqa: BLE001 -- every failure is logged on the row
                row.error = str(e)[:500] or type(e).__name__
                if row.attempts < MAX_ATTEMPTS and ch is not None:
                    row.status = "failed"
                    row.next_try_at = utcnow() + BACKOFF[min(row.attempts - 1, len(BACKOFF) - 1)]
                else:
                    row.status, row.next_try_at = "failed", None
                stats["failed"] += 1
                log.warning("notify: %s via %s failed: %s", row.event,
                            ch.name if ch else row.channel_id, row.error)
            await session.commit()
        for ev in pubs:
            await realtime.publish(redis, ev)
    return stats


# ── Entry points ────────────────────────────────────────────────────────────

async def dispatch_alert(alert_id: int, *, redis=None, now: datetime | None = None,
                         cfg: Cfg | None = None) -> dict:
    from app.core.database import AsyncSessionLocal
    from app.models.active_alert import ActiveAlert
    now = now or utcnow()
    async with AsyncSessionLocal() as session:
        cfg = cfg or await Cfg.load(session)
        alert = await session.get(ActiveAlert, alert_id)
        if alert is None or not cfg.policies:
            return {"claimed": 0}
        won = await plan_alert(session, cfg, alert, now)
        await session.commit()
    stats = await deliver(won, redis=redis)
    return {"claimed": len(won), **stats}


async def sweep(*, redis=None, now: datetime | None = None) -> dict:
    """Everything that changed in the window, due escalations, and retries."""
    from app.core.database import AsyncSessionLocal
    from app.models.active_alert import ActiveAlert as A
    from app.models.notification import NotificationLog as L
    now = now or utcnow()
    lo = now - WINDOW
    stats = {"alarms": 0, "claimed": 0, "sent": 0, "failed": 0, "retried": 0}
    async with AsyncSessionLocal() as session:
        cfg = await Cfg.load(session)
        ids: set[int] = set()
        if cfg.policies:
            ids.update((await session.execute(select(A.id).where(or_(
                A.workflow_at > lo, A.acknowledged_at > lo, A.assigned_at > lo,
                A.overdue_at > lo, A.resolved_at > lo,
                and_(A.response_due_at > lo, A.response_due_at <= now))).limit(BATCH * 4))).scalars())
            ids.update((await session.execute(select(L.alert_id).distinct().join(
                A, A.id == L.alert_id).where(
                L.event == "raised", L.step == 0, L.at > now - ESCALATION_LOOKBACK,
                A.resolved_at.is_(None)).limit(BATCH * 4))).scalars())
        won = []
        for aid in sorted(i for i in ids if i):
            alert = await session.get(A, aid)
            if alert is not None:
                won += await plan_alert(session, cfg, alert, now)
        stats["alarms"] = len(ids)
        # Retries: failed and due, or pending and abandoned by a crashed run.
        retry = list((await session.execute(select(L.id).where(or_(
            and_(L.status == "failed", L.next_try_at.isnot(None), L.next_try_at <= now),
            and_(L.status == "pending", L.at < now - STALE_PENDING))).limit(BATCH))).scalars())
        await session.commit()
    stats["claimed"] = len(won)
    stats["retried"] = len(retry)
    r = await deliver(won + retry, redis=redis)
    stats["sent"], stats["failed"] = r["sent"], r["failed"]
    return stats


async def listen(redis_url: str, stop, *, redis=None) -> None:
    """Dispatch as soon as K4 says an alarm changed. The sweep is the safety net."""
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
            if data.get("type") in ("workflow", "alarm_update") and data.get("alert_id"):
                try:
                    await dispatch_alert(int(data["alert_id"]), redis=redis)
                except Exception:
                    log.exception("notify: dispatch for alarm %s failed", data.get("alert_id"))
    finally:
        await pubsub.unsubscribe(realtime.CHANNEL)
        await pubsub.aclose()
        await sub_client.aclose()


SAMPLE = SimpleNamespace(id=0, severity="major", message="Test notification from NetOrbit NMS",
                         source="test", category="other", lifecycle="new", impact="medium",
                         triggered_at=None, due_at=None, value=None, metric_name=None, count=1)


async def test_channel(session, ch, user, *, redis=None) -> dict:
    """Send a sample through one channel now; pop-ups and audio go to the caller."""
    from app.models.notification import NotificationLog as L
    kind = C.REGISTRY.get(ch.kind)
    if kind is None or not kind.available:
        raise C.ConfigError(f"{ch.kind} delivery is not available")
    sample = SimpleNamespace(**{**vars(SAMPLE), "triggered_at": utcnow()})
    ctx = R.context(sample, None, event="test", policy="(test)", recipients=[user.username])
    ctx["device"] = "Test device"
    detail = {"context": json.loads(json.dumps(ctx, default=str)), "channel": ch.name, "test": True}
    if kind.personal:
        detail["title"] = R.render((ch.config or {}).get("title") or R.DEFAULT_TITLE, ctx)
        detail["text"] = R.render((ch.config or {}).get("text") or R.DEFAULT_TEXT, ctx)
    row = L(at=utcnow(), channel_id=ch.id, event="test", step=0, ref=utcnow().isoformat(),
            kind=ch.kind, status="pending", attempts=MAX_ATTEMPTS - 1,
            recipients=[user.id] if kind.personal else [], detail=detail)
    session.add(row)
    await session.commit()
    await deliver([row.id], redis=redis)
    await session.refresh(row)
    return {"status": row.status, "error": row.error, "result": row.detail.get("result")}


async def purge(session, log_days: int, inbox_days: int = 30) -> int:
    from app.models.notification import NotificationInbox, NotificationLog
    now = utcnow()
    n = (await session.execute(delete(NotificationInbox).where(
        NotificationInbox.acknowledged_at.isnot(None),
        NotificationInbox.acknowledged_at < now - timedelta(days=inbox_days)))).rowcount or 0
    n += (await session.execute(delete(NotificationLog).where(
        NotificationLog.at < now - timedelta(days=log_days)))).rowcount or 0
    return n


async def acknowledge_inbox(session, user_id: int, ids: list[int] | None) -> int:
    from app.models.notification import NotificationInbox as I
    q = update(I).where(I.user_id == user_id, I.acknowledged_at.is_(None))
    if ids is not None:
        q = q.where(I.id.in_(ids))
    return (await session.execute(q.values(acknowledged_at=utcnow()))).rowcount or 0

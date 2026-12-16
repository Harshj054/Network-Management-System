"""Notification channels and policies (Task 5.1, RFP #14, #22, #11).

Channels and policies are administrator settings; the delivery log is for
administrators. Everyone has their own pop-up inbox and audio preferences.
Email and SMS appear in the registry as unavailable slots.
"""
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import get_current_user, require_role
from app.api.scope_labels import check_scope, redis_client, scope_label
from app.core.database import get_db
from app.core.security import encrypt_value
from app.models.notification import (
    NotificationChannel, NotificationInbox, NotificationLog, NotificationPolicy,
    NotificationPreference,
)
from app.models.user import User
from app.models.workflow import Team
from app.notify import channels as C
from app.notify import dispatcher as D
from app.notify import render as R
from app.schemas.notification import (
    AckIn, ChannelIn, ChannelOut, InboxOut, LogOut, PolicyIn, PolicyOut, PrefsIn, PrefsOut,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])
ADMIN = ["admin"]


@router.get("/registry")
async def registry(_: User = Depends(require_role(ADMIN))):
    return {
        "kinds": [{"key": k.key, "label": k.label, "available": k.available,
                   "personal": k.personal, "secret_label": k.secret_label, "note": k.note}
                  for k in C.REGISTRY.values()],
        "variables": R.VARIABLES,
        "scripts": C.allowed_scripts(),
        "script_dir": str(C.script_dir()),
        "sounds": list(C.SOUNDS),
        "events": ["raised", "acknowledged", "assigned", "response_overdue", "overdue", "cleared"],
        "default_title": R.DEFAULT_TITLE,
        "enterprise_oid": C.NMS_ENTERPRISE_OID,
    }


# ── Channels ────────────────────────────────────────────────────────────────

async def _channel_out(db, ch: NotificationChannel) -> ChannelOut:
    o = ChannelOut.model_validate(ch)
    o.has_secret = bool(ch.secret_encrypted)
    pols = (await db.execute(select(NotificationPolicy.name, NotificationPolicy.steps))).all()
    o.used_by = [n for n, steps in pols if any(ch.id in (s.get("channel_ids") or [])
                                               for s in steps or [])]
    return o


def _validated(body: ChannelIn) -> dict:
    try:
        return C.validate(body.kind, body.config)
    except C.ConfigError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(e))


async def _unique(db, model, name, rid=None):
    q = select(model.id).where(model.name == name)
    if rid is not None:
        q = q.where(model.id != rid)
    if (await db.execute(q)).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="That name is already used")


@router.get("/channels", response_model=list[ChannelOut])
async def list_channels(db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(ADMIN))):
    rows = (await db.execute(select(NotificationChannel).order_by(NotificationChannel.name))).scalars()
    return [await _channel_out(db, c) for c in rows]


@router.post("/channels", response_model=ChannelOut, status_code=status.HTTP_201_CREATED)
async def create_channel(body: ChannelIn, db: AsyncSession = Depends(get_db),
                         _: User = Depends(require_role(ADMIN))):
    config = _validated(body)
    await _unique(db, NotificationChannel, body.name)
    ch = NotificationChannel(name=body.name, description=body.description, kind=body.kind,
                             enabled=body.enabled, config=config,
                             secret_encrypted=encrypt_value(body.secret) if body.secret else None)
    db.add(ch)
    await db.commit()
    await db.refresh(ch)
    return await _channel_out(db, ch)


@router.put("/channels/{cid}", response_model=ChannelOut)
async def update_channel(cid: int, body: ChannelIn, db: AsyncSession = Depends(get_db),
                         _: User = Depends(require_role(ADMIN))):
    ch = await db.get(NotificationChannel, cid)
    if ch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Channel not found")
    if body.kind != ch.kind:
        raise HTTPException(422, detail="A channel's kind cannot change; create a new one")
    config = _validated(body)
    await _unique(db, NotificationChannel, body.name, cid)
    ch.name, ch.description, ch.enabled, ch.config = body.name, body.description, body.enabled, config
    if body.secret is not None:
        ch.secret_encrypted = encrypt_value(body.secret) if body.secret else None
    await db.commit()
    await db.refresh(ch)
    return await _channel_out(db, ch)


@router.delete("/channels/{cid}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_channel(cid: int, db: AsyncSession = Depends(get_db),
                         _: User = Depends(require_role(ADMIN))):
    ch = await db.get(NotificationChannel, cid)
    if ch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Channel not found")
    used = (await _channel_out(db, ch)).used_by
    if used:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            detail=f"Used by policies: {', '.join(used)}. Remove it from them first.")
    await db.delete(ch)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/channels/{cid}/test")
async def test_channel(cid: int, db: AsyncSession = Depends(get_db),
                       user: User = Depends(require_role(ADMIN))):
    ch = await db.get(NotificationChannel, cid)
    if ch is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Channel not found")
    redis = await redis_client()
    try:
        out = await D.test_channel(db, ch, user, redis=redis)
    except C.ConfigError as e:
        raise HTTPException(422, detail=str(e))
    finally:
        if redis is not None:
            await redis.aclose()
    await audit.record(db, "notification.channel.test", object_type="notification_channel",
                       object_id=str(ch.id), object_label=ch.name,
                       outcome=audit.OUTCOME_SUCCESS if out["status"] == "sent"
                       else audit.OUTCOME_FAILURE,
                       detail={"kind": ch.kind, "status": out["status"], "error": out["error"]})
    await db.commit()
    return out


# ── Policies ────────────────────────────────────────────────────────────────

async def _policy_out(db, p: NotificationPolicy) -> PolicyOut:
    o = PolicyOut.model_validate(p)
    o.scope_label = await scope_label(db, p.scope_type, p.scope_id)
    o.active_now = p.enabled and R.in_schedule(p.schedule or [], D.utcnow())
    return o


async def _check_policy(db, body: PolicyIn) -> dict:
    await check_scope(db, body.scope_type, body.scope_id)
    chans = {c.id: c for c in (await db.execute(select(NotificationChannel))).scalars()}
    users = {u for (u,) in (await db.execute(select(User.id).where(User.is_active.is_(True)))).all()}
    teams = {t for (t,) in (await db.execute(select(Team.id))).all()}
    needs_people = False
    for s in body.steps:
        for cid in s.channel_ids:
            if cid not in chans:
                raise HTTPException(404, detail=f"Channel #{cid} not found")
            if C.REGISTRY[chans[cid].kind].personal:
                needs_people = True
        if set(s.user_ids) - users:
            raise HTTPException(404, detail="A person in an escalation step was not found")
        if set(s.team_ids) - teams:
            raise HTTPException(404, detail="A team in an escalation step was not found")
    if set(body.user_ids) - users:
        raise HTTPException(404, detail="A recipient was not found")
    if set(body.team_ids) - teams:
        raise HTTPException(404, detail="A recipient team was not found")
    if needs_people and not (body.user_ids or body.team_ids or body.notify_assignee
                             or any(s.user_ids or s.team_ids for s in body.steps)):
        raise HTTPException(422, detail="Pop-up and audio channels need recipients")
    data = body.model_dump()
    data["schedule"] = R.validate_schedule(data["schedule"])
    return data


@router.get("/policies", response_model=list[PolicyOut])
async def list_policies(db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(ADMIN))):
    rows = (await db.execute(select(NotificationPolicy).order_by(
        NotificationPolicy.priority, NotificationPolicy.id))).scalars()
    return [await _policy_out(db, p) for p in rows]


@router.post("/policies", response_model=PolicyOut, status_code=status.HTTP_201_CREATED)
async def create_policy(body: PolicyIn, db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(ADMIN))):
    data = await _check_policy(db, body)
    await _unique(db, NotificationPolicy, body.name)
    p = NotificationPolicy(**data)
    db.add(p)
    await db.commit()
    await db.refresh(p)
    return await _policy_out(db, p)


@router.put("/policies/{pid}", response_model=PolicyOut)
async def update_policy(pid: int, body: PolicyIn, db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(ADMIN))):
    p = await db.get(NotificationPolicy, pid)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Policy not found")
    data = await _check_policy(db, body)
    await _unique(db, NotificationPolicy, body.name, pid)
    for k, v in data.items():
        setattr(p, k, v)
    await db.commit()
    await db.refresh(p)
    return await _policy_out(db, p)


@router.delete("/policies/{pid}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_policy(pid: int, db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(ADMIN))):
    p = await db.get(NotificationPolicy, pid)
    if p is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Policy not found")
    await db.delete(p)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Delivery log ────────────────────────────────────────────────────────────

@router.get("/log", response_model=list[LogOut])
async def delivery_log(
    alert_id: int | None = None, policy_id: int | None = None, channel_id: int | None = None,
    status_: str | None = Query(None, alias="status", pattern="^(pending|sent|failed|throttled|skipped)$"),
    hours: int = Query(24, ge=1, le=24 * 90),
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db), _: User = Depends(require_role(ADMIN)),
):
    q = select(NotificationLog).where(NotificationLog.at > D.utcnow() - timedelta(hours=hours))
    if alert_id is not None:
        q = q.where(NotificationLog.alert_id == alert_id)
    if policy_id is not None:
        q = q.where(NotificationLog.policy_id == policy_id)
    if channel_id is not None:
        q = q.where(NotificationLog.channel_id == channel_id)
    if status_:
        q = q.where(NotificationLog.status == status_)
    rows = (await db.execute(q.order_by(NotificationLog.id.desc()).limit(limit))).scalars().all()
    out = []
    for r in rows:
        o = LogOut.model_validate(r)
        o.policy_name = r.detail.get("policy")
        o.channel_name = r.detail.get("channel")
        o.result = r.detail.get("result")
        out.append(o)
    return out


@router.get("/summary")
async def summary(db: AsyncSession = Depends(get_db), _: User = Depends(require_role(ADMIN))):
    since = D.utcnow() - timedelta(hours=24)
    counts = dict((await db.execute(select(NotificationLog.status, func.count()).where(
        NotificationLog.at > since).group_by(NotificationLog.status))).all())
    return {"last_24h": counts,
            "channels": (await db.execute(select(func.count()).select_from(NotificationChannel))).scalar_one(),
            "policies": (await db.execute(select(func.count()).select_from(NotificationPolicy))).scalar_one()}


# ── Everyone: inbox and audio preferences ──────────────────────────────────

@router.get("/inbox", response_model=list[InboxOut])
async def inbox(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    rows = (await db.execute(select(NotificationInbox).where(
        NotificationInbox.user_id == user.id, NotificationInbox.acknowledged_at.is_(None))
        .order_by(NotificationInbox.id.desc()).limit(200))).scalars().all()
    return rows


@router.post("/inbox/ack")
async def ack_inbox(body: AckIn, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    """Acknowledge pop-ups (all of one's own when `ids` is omitted). Audio
    entries are acknowledged by the browser once played, and not audited."""
    popups = 0
    if body.ids is None or body.ids:
        q = select(func.count()).where(NotificationInbox.user_id == user.id,
                                       NotificationInbox.acknowledged_at.is_(None),
                                       NotificationInbox.kind == "popup")
        if body.ids is not None:
            q = q.where(NotificationInbox.id.in_(body.ids))
        popups = (await db.execute(q)).scalar_one()
    n = await D.acknowledge_inbox(db, user.id, body.ids)
    if popups:
        await audit.record(db, "notification.popup.ack", object_type="notification_inbox",
                           object_id=str(body.ids[0]) if body.ids and len(body.ids) == 1 else None,
                           detail={"count": popups, "all": body.ids is None})
    await db.commit()
    return {"acknowledged": n}


def _prefs(p: NotificationPreference | None) -> PrefsOut:
    audio = {sev: {**C.DEFAULT_AUDIO[sev], **((p.audio or {}).get(sev, {}) if p else {})}
             for sev in C.SEVERITIES}
    return PrefsOut(muted=bool(p and p.muted), audio=audio)


@router.get("/preferences", response_model=PrefsOut)
async def get_prefs(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    return _prefs(await db.get(NotificationPreference, user.id))


@router.put("/preferences", response_model=PrefsOut)
async def set_prefs(body: PrefsIn, db: AsyncSession = Depends(get_db),
                    user: User = Depends(get_current_user)):
    p = await db.get(NotificationPreference, user.id)
    if p is None:
        p = NotificationPreference(user_id=user.id)
        db.add(p)
    p.muted = body.muted
    p.audio = {k: v.model_dump() for k, v in body.audio.items()}
    await db.commit()
    await db.refresh(p)
    return _prefs(p)

"""Event ingestion, classification and history API (Task 4.3, RFP #15, #11).

`POST /api/events/ingest` is for third-party tools. It does not take a user
login: each push source has its own API key, sent as `X-API-Key: <key>` or
`Authorization: Bearer <key>`. Only the key's SHA-256 is stored, and the
key is shown once, when it is made.
"""
from __future__ import annotations

import hmac
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import OPERATIONS_ROLES, require_role
from app.api.scope_labels import redis_client
from app.core.access import allowed_device_ids
from app.core.database import get_db
from app.core.security import encrypt_value
from app.events import classify as CL
from app.events import ingest as ING
from app.events import poller
from app.models.device import Device
from app.models.event import CATEGORIES, ClassificationRule, Event, EventSource
from app.models.user import User
from app.schemas.events import (
    ClassificationRuleIn, ClassificationRuleOut, EventOut, EventSourceCreated, EventSourceIn,
    EventSourceOut, MappingTestIn,
)

router = APIRouter(prefix="/events", tags=["events"])
ADMIN = ["admin"]
READ = OPERATIONS_ROLES + ["auditor"]


def _now():
    return datetime.now(timezone.utc)


# ── Ingest (API key) ───────────────────────────────────────────────────────

def _key_from(x_api_key: str | None, authorization: str | None) -> str | None:
    if x_api_key:
        return x_api_key.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


@router.post("/ingest")
async def ingest(payload: Any = Body(...), x_api_key: str | None = Header(None),
                 authorization: str | None = Header(None),
                 db: AsyncSession = Depends(get_db)):
    """Accepts one event, a list, or {"events": [...]} (at most 500)."""
    key = _key_from(x_api_key, authorization)
    if not key:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="API key required",
                            headers={"WWW-Authenticate": "Bearer"})
    digest = ING.hash_key(key)
    src = (await db.execute(select(EventSource).where(
        EventSource.api_key_hash == digest))).scalar_one_or_none()
    if src is None or not hmac.compare_digest(src.api_key_hash or "", digest):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid API key",
                            headers={"WWW-Authenticate": "Bearer"})
    if not src.enabled:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="This event source is disabled")
    if isinstance(payload, dict) and isinstance(payload.get("events"), list):
        items = payload["events"]
    elif isinstance(payload, list):
        items = payload
    else:
        items = [payload]
    if len(items) > ING.MAX_BATCH:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            detail=f"At most {ING.MAX_BATCH} events per request")
    redis = await redis_client()
    try:
        res = await ING.ingest(db, src, items, redis=redis)
        await db.commit()
    finally:
        if redis is not None:
            await redis.aclose()
    return {"source": src.name, **res.as_dict()}


# ── History ────────────────────────────────────────────────────────────────

def _csv(v: str | None) -> list[str] | None:
    return [x.strip() for x in v.split(",") if x.strip()] if v else None


@router.get("", response_model=list[EventOut])
async def list_events(
    response: Response,
    category: str | None = None, severity: str | None = None, action: str | None = None,
    source_id: int | None = None, device_id: int | None = None,
    q: str | None = Query(None, max_length=200),
    start: datetime | None = None, end: datetime | None = None,
    limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db), user: User = Depends(require_role(READ)),
):
    stmt = select(Event)
    scope = await allowed_device_ids(db, user)
    if scope is not None:
        stmt = stmt.where(Event.device_id.in_(scope or {-1}))
    for col, vals in ((Event.category, _csv(category)), (Event.severity, _csv(severity)),
                      (Event.action, _csv(action))):
        if vals:
            stmt = stmt.where(col.in_(vals))
    if source_id is not None:
        stmt = stmt.where(Event.source_id == source_id)
    if device_id is not None:
        stmt = stmt.where(Event.device_id == device_id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(Event.message.ilike(like), Event.host.ilike(like),
                              Event.source_name.ilike(like)))
    if start:
        stmt = stmt.where(Event.received_at >= start)
    if end:
        stmt = stmt.where(Event.received_at <= end)
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    response.headers["X-Total-Count"] = str(total)
    rows = (await db.execute(stmt.order_by(Event.id.desc()).limit(limit).offset(offset))
            ).scalars().all()
    ids = {r.device_id for r in rows if r.device_id}
    labels = {d.id: d.label for d in (await db.execute(select(Device).where(
        Device.id.in_(ids or {-1})))).scalars().all()}
    out = []
    for r in rows:
        o = EventOut.model_validate(r)
        o.device_label = labels.get(r.device_id)
        out.append(o)
    return out


@router.get("/summary")
async def summary(hours: int = Query(24, ge=1, le=24 * 90), db: AsyncSession = Depends(get_db),
                  user: User = Depends(require_role(READ))):
    """Counts by category, severity and action, for the filter chips."""
    since = _now() - timedelta(hours=hours)
    stmt = select(Event.category, Event.severity, Event.action, func.count()).where(
        Event.received_at >= since)
    scope = await allowed_device_ids(db, user)
    if scope is not None:
        stmt = stmt.where(Event.device_id.in_(scope or {-1}))
    rows = (await db.execute(stmt.group_by(Event.category, Event.severity, Event.action))).all()
    out = {"categories": {c: 0 for c in CATEGORIES}, "severities": {}, "actions": {}, "total": 0}
    for c, s, a, n in rows:
        out["categories"][c] = out["categories"].get(c, 0) + n
        out["severities"][s] = out["severities"].get(s, 0) + n
        out["actions"][a] = out["actions"].get(a, 0) + n
        out["total"] += n
    return out


# ── Sources ────────────────────────────────────────────────────────────────

async def _source_out(db, s: EventSource, cls=EventSourceOut, **extra):
    o = cls.model_validate(s)
    o.has_secret = bool(s.secret_encrypted)
    o.events_24h = (await db.execute(select(func.count()).where(
        Event.source_id == s.id, Event.received_at >= _now() - timedelta(hours=24)))).scalar_one()
    for k, v in extra.items():
        setattr(o, k, v)
    return o


async def _get_source(db, sid: int) -> EventSource:
    s = await db.get(EventSource, sid)
    if s is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Event source not found")
    return s


async def _unique_source(db, name, sid=None):
    q = select(EventSource.id).where(EventSource.name == name)
    if sid is not None:
        q = q.where(EventSource.id != sid)
    if (await db.execute(q)).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A source with that name exists")


@router.get("/sources", response_model=list[EventSourceOut])
async def list_sources(db: AsyncSession = Depends(get_db),
                       _: User = Depends(require_role(READ))):
    rows = (await db.execute(select(EventSource).order_by(EventSource.name))).scalars().all()
    return [await _source_out(db, s) for s in rows]


@router.post("/sources", response_model=EventSourceCreated, status_code=status.HTTP_201_CREATED)
async def create_source(body: EventSourceIn, db: AsyncSession = Depends(get_db),
                        user: User = Depends(require_role(ADMIN))):
    await _unique_source(db, body.name)
    data = body.model_dump(exclude={"secret"})
    s = EventSource(**data, created_by=user.id)
    if body.secret:
        s.secret_encrypted = encrypt_value(body.secret)
    key = None
    if body.kind == "push":
        key, s.api_key_hash, s.api_key_prefix = ING.new_api_key()
    db.add(s)
    await db.commit()
    await db.refresh(s)
    return await _source_out(db, s, EventSourceCreated, api_key=key)


@router.put("/sources/{sid}", response_model=EventSourceOut)
async def update_source(sid: int, body: EventSourceIn, db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(ADMIN))):
    s = await _get_source(db, sid)
    await _unique_source(db, body.name, sid)
    if body.kind != s.kind:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            detail="A source cannot switch between push and poll; make a new one")
    for k, v in body.model_dump(exclude={"secret"}).items():
        setattr(s, k, v)
    if body.secret is not None:
        s.secret_encrypted = encrypt_value(body.secret) if body.secret else None
    await db.commit()
    await db.refresh(s)
    return await _source_out(db, s)


@router.post("/sources/{sid}/rotate-key", response_model=EventSourceCreated)
async def rotate_key(sid: int, db: AsyncSession = Depends(get_db),
                     _: User = Depends(require_role(ADMIN))):
    """Issue a new API key; the old one stops working at once."""
    s = await _get_source(db, sid)
    if s.kind != "push":
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Only push sources have API keys")
    key, s.api_key_hash, s.api_key_prefix = ING.new_api_key()
    await audit.record(db, "event_source.rotate_key", object_type="event_source",
                       object_id=str(s.id), object_label=s.name,
                       detail={"prefix": s.api_key_prefix})
    await db.commit()
    await db.refresh(s)
    return await _source_out(db, s, EventSourceCreated, api_key=key)


@router.delete("/sources/{sid}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_source(sid: int, db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(ADMIN))):
    """The source's events stay in the history under its name."""
    s = await _get_source(db, sid)
    await db.delete(s)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/sources/{sid}/poll")
async def poll_now(sid: int, db: AsyncSession = Depends(get_db),
                   _: User = Depends(require_role(ADMIN))):
    s = await _get_source(db, sid)
    if s.kind != "poll":
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Only polled sources can be polled")
    await audit.record(db, "event_source.poll", object_type="event_source",
                       object_id=str(s.id), object_label=s.name)
    await db.commit()
    redis = await redis_client()
    try:
        return await poller.poll_source(sid, redis=redis)
    finally:
        if redis is not None:
            await redis.aclose()


@router.post("/test-mapping")
async def test_mapping(body: MappingTestIn, db: AsyncSession = Depends(get_db),
                       _: User = Depends(require_role(ADMIN))):
    """Show how a sample payload would be read and classified. Stores nothing."""
    try:
        mapping = CL.validate_mapping(body.mapping)
        items = poller.extract_items(body.sample, body.items_path)
    except ValueError as e:
        raise HTTPException(422, detail=str(e))
    rules = await ING.load_rules(db)
    finder = ING.DeviceFinder(db)
    out = []
    for item in items[:50]:
        n = CL.normalise(item, mapping)
        v = CL.classify(n, rules, body.source_id, body.default_category)
        out.append({"message": n.message, "raw_severity": n.raw_severity,
                    "severity": v.severity.value, "category": v.category, "action": v.action,
                    "rule_id": v.rule_id, "status": n.status, "host": n.host, "ip": n.ip,
                    "device_id": await finder.find(n), "external_id": n.external_id,
                    "fingerprint": CL.fingerprint(n), "occurred_at": n.occurred_at})
    return {"items": len(items), "results": out}


# ── Classification rules ──────────────────────────────────────────────────

async def _rule_out(db, r: ClassificationRule) -> ClassificationRuleOut:
    o = ClassificationRuleOut.model_validate(r)
    if r.source_id:
        s = await db.get(EventSource, r.source_id)
        o.source_name = s.name if s else None
    return o


async def _check_source(db, sid):
    if sid is not None and await db.get(EventSource, sid) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Event source not found")


@router.get("/rules", response_model=list[ClassificationRuleOut])
async def list_rules(db: AsyncSession = Depends(get_db), _: User = Depends(require_role(READ))):
    rows = (await db.execute(select(ClassificationRule).order_by(
        ClassificationRule.priority, ClassificationRule.id))).scalars().all()
    return [await _rule_out(db, r) for r in rows]


@router.post("/rules", response_model=ClassificationRuleOut, status_code=status.HTTP_201_CREATED)
async def create_rule(body: ClassificationRuleIn, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
    await _check_source(db, body.source_id)
    r = ClassificationRule(**body.model_dump())
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return await _rule_out(db, r)


@router.put("/rules/{rid}", response_model=ClassificationRuleOut)
async def update_rule(rid: int, body: ClassificationRuleIn, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
    r = await db.get(ClassificationRule, rid)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Rule not found")
    await _check_source(db, body.source_id)
    for k, v in body.model_dump().items():
        setattr(r, k, v)
    await db.commit()
    await db.refresh(r)
    return await _rule_out(db, r)


@router.delete("/rules/{rid}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(rid: int, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
    r = await db.get(ClassificationRule, rid)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Rule not found")
    await db.delete(r)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{event_id}", response_model=EventOut)
async def get_event(event_id: int, db: AsyncSession = Depends(get_db),
                    user: User = Depends(require_role(READ))):
    e = await db.get(Event, event_id)
    scope = await allowed_device_ids(db, user)
    if e is None or (scope is not None and e.device_id not in scope):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Event not found")
    o = EventOut.model_validate(e)
    if e.device_id:
        d = await db.get(Device, e.device_id)
        o.device_label = d.label if d else None
    return o



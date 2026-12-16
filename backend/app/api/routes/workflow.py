"""Alarm workflow API (Task 4.4, RFP #16, #11 designated person).

Teams, assignment rules, deadline policies and stakeholder rules are
administrator settings. Operators work alarms: assign, note, set impact.
Stakeholder rules record who should be told; nothing is delivered (5.1).
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.alarms import workflow as WF
from app.api.deps import OPERATIONS_ROLES, get_current_user, require_role
from app.api.scope_labels import check_scope, redis_client, scope_label
from app.core import realtime
from app.core.access import allowed_device_ids, ensure_can_change
from app.core.database import get_db
from app.models.active_alert import ActiveAlert
from app.models.user import User
from app.models.workflow import (
    AlarmActivity, AssignmentRule, DeadlinePolicy, StakeholderRule, Team, TeamMember,
)
from app.schemas.workflow import (
    ActivityOut, AssignIn, AssignmentRuleIn, AssignmentRuleOut, DeadlinePolicyIn,
    DeadlinePolicyOut, ImpactIn, NoteIn, StakeholderRuleIn, StakeholderRuleOut, TeamIn, TeamOut,
    TeamMemberOut,
)

router = APIRouter(tags=["workflow"])
ADMIN = ["admin"]
CHANGE = ["admin", "operator"]


def _now():
    return datetime.now(timezone.utc)


async def _users(db, ids) -> dict:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return dict((await db.execute(select(User.id, User.username).where(User.id.in_(ids)))).all())


async def _check_user(db, uid):
    if uid is not None:
        u = await db.get(User, uid)
        if u is None or not u.is_active:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="User not found")


async def _check_team(db, tid):
    if tid is not None and await db.get(Team, tid) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Team not found")


# ── Teams ──────────────────────────────────────────────────────────────────

async def _team_out(db, t: Team) -> TeamOut:
    names = await _users(db, [m.user_id for m in t.members])
    o = TeamOut(id=t.id, name=t.name, description=t.description, enabled=t.enabled,
                members=[TeamMemberOut(id=m.id, user_id=m.user_id, role=m.role,
                                       username=names.get(m.user_id)) for m in t.members])
    o.open_alarms = (await db.execute(select(func.count()).where(
        ActiveAlert.assignee_team_id == t.id, ActiveAlert.resolved_at.is_(None)))).scalar_one()
    return o


@router.get("/teams", response_model=list[TeamOut])
async def list_teams(db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    rows = (await db.execute(select(Team).order_by(Team.name))).scalars().all()
    return [await _team_out(db, t) for t in rows]


async def _apply_team(db, t: Team, body: TeamIn):
    for m in body.members:
        await _check_user(db, m.user_id)
    if len({m.user_id for m in body.members}) != len(body.members):
        raise HTTPException(422, detail="A person is listed twice")
    t.name, t.description, t.enabled = body.name, body.description, body.enabled
    current = {m.user_id: m for m in t.members}
    keep = []
    for m in body.members:
        row = current.get(m.user_id) or TeamMember(user_id=m.user_id)
        row.role = m.role
        keep.append(row)
    t.members = keep


async def _unique_team(db, name, tid=None):
    q = select(Team.id).where(Team.name == name)
    if tid is not None:
        q = q.where(Team.id != tid)
    if (await db.execute(q)).scalar_one_or_none():
        raise HTTPException(status.HTTP_409_CONFLICT, detail="A team with that name exists")


@router.post("/teams", response_model=TeamOut, status_code=status.HTTP_201_CREATED)
async def create_team(body: TeamIn, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
    await _unique_team(db, body.name)
    t = Team(name=body.name)
    t.members = []
    await _apply_team(db, t, body)
    db.add(t)
    await db.commit()
    t = (await db.execute(select(Team).where(Team.id == t.id))).scalar_one()
    return await _team_out(db, t)


@router.put("/teams/{tid}", response_model=TeamOut)
async def update_team(tid: int, body: TeamIn, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
    t = await db.get(Team, tid)
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Team not found")
    await _unique_team(db, body.name, tid)
    await _apply_team(db, t, body)
    await db.commit()
    await db.refresh(t)
    return await _team_out(db, t)


@router.delete("/teams/{tid}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_team(tid: int, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
    """Its rules go with it; alarms it held become unassigned (to the team)."""
    t = await db.get(Team, tid)
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Team not found")
    await db.delete(t)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ── Assignment and stakeholder rules ──────────────────────────────────────

async def _scoped_out(db, r, cls):
    o = cls.model_validate(r)
    o.scope_label = await scope_label(db, r.scope_type, r.scope_id)
    if r.team_id:
        t = await db.get(Team, r.team_id)
        o.team_name = t.name if t else None
    if r.user_id:
        o.user_name = (await _users(db, [r.user_id])).get(r.user_id)
    return o


def _crud(path: str, model, schema_in, schema_out, label: str):
    @router.get(path, response_model=list[schema_out], name=f"list_{model.__tablename__}")
    async def _list(db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
        order = [model.priority, model.id] if hasattr(model, "priority") else [model.id]
        rows = (await db.execute(select(model).order_by(*order))).scalars().all()
        return [await _scoped_out(db, r, schema_out) for r in rows]

    async def _validate(db, body):
        await check_scope(db, body.scope_type, body.scope_id)
        await _check_team(db, body.team_id)
        await _check_user(db, body.user_id)

    @router.post(path, response_model=schema_out, status_code=status.HTTP_201_CREATED,
                 name=f"create_{model.__tablename__}")
    async def _create(body: schema_in, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
        await _validate(db, body)
        r = model(**body.model_dump())
        db.add(r)
        await db.commit()
        await db.refresh(r)
        return await _scoped_out(db, r, schema_out)

    @router.put(path + "/{rid}", response_model=schema_out, name=f"update_{model.__tablename__}")
    async def _update(rid: int, body: schema_in, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
        r = await db.get(model, rid)
        if r is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"{label} not found")
        await _validate(db, body)
        for k, v in body.model_dump().items():
            setattr(r, k, v)
        await db.commit()
        await db.refresh(r)
        return await _scoped_out(db, r, schema_out)

    @router.delete(path + "/{rid}", status_code=status.HTTP_204_NO_CONTENT,
                   name=f"delete_{model.__tablename__}")
    async def _delete(rid: int, db: AsyncSession = Depends(get_db),
                      _: User = Depends(require_role(ADMIN))):
        r = await db.get(model, rid)
        if r is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"{label} not found")
        await db.delete(r)
        await db.commit()
        return Response(status_code=status.HTTP_204_NO_CONTENT)


_crud("/workflow/assignment-rules", AssignmentRule, AssignmentRuleIn, AssignmentRuleOut,
      "Assignment rule")
_crud("/workflow/stakeholder-rules", StakeholderRule, StakeholderRuleIn, StakeholderRuleOut,
      "Stakeholder rule")


# ── Deadline policies ─────────────────────────────────────────────────────

@router.get("/workflow/deadlines", response_model=list[DeadlinePolicyOut])
async def list_deadlines(db: AsyncSession = Depends(get_db), _: User = Depends(get_current_user)):
    order = {"critical": 0, "major": 1, "minor": 2, "warning": 3}
    imp = {"high": 0, "medium": 1, "low": 2}
    rows = (await db.execute(select(DeadlinePolicy))).scalars().all()
    return sorted(rows, key=lambda p: (order[p.severity], imp[p.impact]))


@router.put("/workflow/deadlines", response_model=list[DeadlinePolicyOut])
async def set_deadlines(body: list[DeadlinePolicyIn], db: AsyncSession = Depends(get_db),
                        _: User = Depends(require_role(ADMIN))):
    """Upsert one row per (severity, impact). New deadlines apply to new alarms."""
    current = {(p.severity, p.impact): p for p in
               (await db.execute(select(DeadlinePolicy))).scalars().all()}
    for b in body:
        row = current.get((b.severity, b.impact))
        if row is None:
            row = DeadlinePolicy(severity=b.severity, impact=b.impact)
            db.add(row)
        row.response_minutes, row.resolution_minutes = b.response_minutes, b.resolution_minutes
    await db.commit()
    return await list_deadlines(db)


# ── Working an alarm ──────────────────────────────────────────────────────

async def _alarm(db, user, alert_id: int, change: bool = True) -> ActiveAlert:
    a = await db.get(ActiveAlert, alert_id)
    scope = await allowed_device_ids(db, user)
    if a is None or (scope is not None and a.device_id not in scope):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Alert not found")
    if change:
        if a.device_id is not None:
            await ensure_can_change(db, user, a.device_id)
        elif user.role != "admin" or user.restricted:
            raise HTTPException(403, detail="Only an administrator can change estate-wide alarms")
    return a


async def _publish(a: ActiveAlert, change: str):
    redis = await redis_client()
    try:
        await realtime.publish(redis, WF._event(a, change))
    finally:
        if redis is not None:
            await redis.aclose()


def _state(a: ActiveAlert) -> dict:
    return {"lifecycle": a.lifecycle, "impact": a.impact, "assignee_team_id": a.assignee_team_id,
            "assignee_user_id": a.assignee_user_id, "assigned_at": a.assigned_at,
            "response_due_at": a.response_due_at, "due_at": a.due_at,
            "overdue": a.overdue_at is not None and a.resolved_at is None,
            "acknowledged_at": a.acknowledged_at}


@router.get("/alerts/{alert_id}/activity", response_model=list[ActivityOut])
async def activity(alert_id: int, db: AsyncSession = Depends(get_db),
                   user: User = Depends(require_role(OPERATIONS_ROLES + ["auditor"]))):
    await _alarm(db, user, alert_id, change=False)
    return (await db.execute(select(AlarmActivity).where(AlarmActivity.alert_id == alert_id)
                             .order_by(AlarmActivity.at, AlarmActivity.id))).scalars().all()


@router.post("/alerts/{alert_id}/assign")
async def assign(alert_id: int, body: AssignIn, db: AsyncSession = Depends(get_db),
                 user: User = Depends(require_role(CHANGE))):
    """Assign to a team and/or a person; both empty unassigns."""
    a = await _alarm(db, user, alert_id)
    if a.resolved_at is not None:
        raise HTTPException(409, detail="This alarm is already resolved")
    await _check_team(db, body.team_id)
    await _check_user(db, body.user_id)
    if body.team_id and body.user_id:
        member = (await db.execute(select(TeamMember.id).where(
            TeamMember.team_id == body.team_id, TeamMember.user_id == body.user_id))
                  ).scalar_one_or_none()
        if member is None:
            raise HTTPException(422, detail="That person is not in that team")
    before = (a.assignee_team_id, a.assignee_user_id)
    a.assignee_team_id, a.assignee_user_id = body.team_id, body.user_id
    a.assigned_at = _now() if (body.team_id or body.user_id) else None
    kind = "assigned" if (body.team_id or body.user_id) else "unassigned"
    await WF.add_activity(db, a.id, kind, user=user, note=body.note, detail={
        "team_id": body.team_id, "user_id": body.user_id,
        "previous_team_id": before[0], "previous_user_id": before[1]})
    if kind == "assigned":
        cfg = await WF.Config.load(db)
        await WF._record_stakeholders(db, cfg, a, "assigned", _now())
    await db.commit()
    await db.refresh(a)
    await _publish(a, kind)
    return _state(a)


@router.post("/alerts/{alert_id}/take")
async def take(alert_id: int, db: AsyncSession = Depends(get_db),
               user: User = Depends(require_role(CHANGE))):
    """Acknowledge and assign to me in one step."""
    a = await _alarm(db, user, alert_id)
    if a.resolved_at is not None:
        raise HTTPException(409, detail="This alarm is already resolved")
    now = _now()
    if a.acknowledged_at is None:
        a.acknowledged_at, a.acknowledged_by = now, user.id
        await WF.add_activity(db, a.id, "acknowledged", user=user, at=now)
    team = a.assignee_team_id
    if team is not None and (await db.execute(select(TeamMember.id).where(
            TeamMember.team_id == team, TeamMember.user_id == user.id))).scalar_one_or_none() is None:
        team = None
    a.assignee_team_id, a.assignee_user_id, a.assigned_at = team, user.id, now
    await WF.add_activity(db, a.id, "assigned", user=user, at=now,
                          detail={"team_id": team, "user_id": user.id, "taken": True})
    await db.commit()
    await db.refresh(a)
    await _publish(a, "assigned")
    return _state(a)


@router.post("/alerts/{alert_id}/note", response_model=ActivityOut,
             status_code=status.HTTP_201_CREATED)
async def add_note(alert_id: int, body: NoteIn, db: AsyncSession = Depends(get_db),
                   user: User = Depends(require_role(CHANGE))):
    a = await _alarm(db, user, alert_id)
    row = await WF.add_activity(db, a.id, "note", user=user, note=body.note)
    await audit.record(db, "alarm.note", object_type="alert", object_id=str(a.id),
                       object_label=a.message[:255], detail={"note": body.note[:500]})
    await db.commit()
    await db.refresh(row)
    await _publish(a, "note")
    return row


@router.post("/alerts/{alert_id}/impact")
async def set_impact(alert_id: int, body: ImpactIn, db: AsyncSession = Depends(get_db),
                     user: User = Depends(require_role(CHANGE))):
    """Change the impact; by default the deadlines move to match, counted
    from when the alarm was raised."""
    a = await _alarm(db, user, alert_id)
    before = a.impact
    a.impact = body.impact
    if body.recompute_deadlines:
        cfg = await WF.Config.load(db)
        a.response_due_at, a.due_at = WF.deadlines_for(cfg, a, a.triggered_at or _now())
        if a.overdue_at is not None and (a.due_at is None or a.due_at > _now()):
            a.overdue_at = None
    await WF.add_activity(db, a.id, "impact", user=user, detail={
        "from": before, "to": body.impact, "due_at": a.due_at})
    await db.commit()
    await db.refresh(a)
    await _publish(a, "impact")
    return _state(a)


@router.get("/workflow/queue")
async def queue(mine: bool = False, team_id: int | None = None, overdue: bool = False,
                unassigned: bool = False, limit: int = Query(200, ge=1, le=1000),
                db: AsyncSession = Depends(get_db),
                user: User = Depends(require_role(OPERATIONS_ROLES + ["auditor"]))):
    """Open alarms to work: mine (me or my teams), a team's, overdue, unassigned."""
    stmt = select(ActiveAlert).where(ActiveAlert.resolved_at.is_(None))
    scope = await allowed_device_ids(db, user)
    if scope is not None:
        stmt = stmt.where(ActiveAlert.device_id.in_(scope or {-1}))
    if mine:
        teams = (await db.execute(select(TeamMember.team_id).where(
            TeamMember.user_id == user.id))).scalars().all()
        stmt = stmt.where(or_(ActiveAlert.assignee_user_id == user.id,
                              ActiveAlert.assignee_team_id.in_(teams or [-1])))
    if team_id is not None:
        stmt = stmt.where(ActiveAlert.assignee_team_id == team_id)
    if overdue:
        stmt = stmt.where(ActiveAlert.overdue_at.isnot(None))
    if unassigned:
        stmt = stmt.where(ActiveAlert.assignee_team_id.is_(None),
                          ActiveAlert.assignee_user_id.is_(None))
    rows = (await db.execute(stmt.order_by(ActiveAlert.due_at.asc().nulls_last(),
                                           ActiveAlert.id.desc()).limit(limit))).scalars().all()
    from app.api.routes.alerts import _decorate
    return await _decorate(db, rows)


@router.get("/workflow/summary")
async def workflow_summary(db: AsyncSession = Depends(get_db),
                           user: User = Depends(require_role(OPERATIONS_ROLES + ["auditor"]))):
    stmt = select(ActiveAlert).where(ActiveAlert.resolved_at.is_(None))
    scope = await allowed_device_ids(db, user)
    if scope is not None:
        stmt = stmt.where(ActiveAlert.device_id.in_(scope or {-1}))
    rows = (await db.execute(stmt)).scalars().all()
    teams = (await db.execute(select(TeamMember.team_id).where(
        TeamMember.user_id == user.id))).scalars().all()
    out = {"new": 0, "acknowledged": 0, "assigned": 0, "overdue": 0, "response_overdue": 0,
           "mine": 0, "unassigned": 0}
    now = _now()
    for a in rows:
        out[a.lifecycle] = out.get(a.lifecycle, 0) + 1
        out["overdue"] += int(a.overdue_at is not None)
        out["response_overdue"] += int(a.acknowledged_at is None and a.response_due_at is not None
                                       and a.response_due_at < now)
        out["mine"] += int(a.assignee_user_id == user.id or a.assignee_team_id in teams)
        out["unassigned"] += int(a.assignee_user_id is None and a.assignee_team_id is None)
    return out



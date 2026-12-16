"""Alarms (RFP #10, #11, #13): lists, detail, acknowledge, clear, unsuppress,
suppression rules and pipeline settings.

"Active" lists show what is open and not suppressed; the Suppressed tab
shows what the pipeline is holding back and why; History is everything.
Acknowledging marks an alarm as owned and leaves it open (decision 18);
clearing closes it by hand.
"""
from __future__ import annotations

from collections import Counter
from typing import Annotated
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.alarms.contract import Severity
from app.alarms import workflow
from app.alarms.pipeline import get_pipeline, notify_config_changed
from app.alarms.suppression import RuleDef, compile_pattern
from app.api.deps import OPERATIONS_ROLES, require_role
from app.core.access import allowed_device_ids, ensure_can_change, load_membership
from app.core.database import get_db
from app.models.active_alert import ActiveAlert
from app.models.alarm import AlarmSettings, SuppressionRule
from app.models.alert_rule import AlertRule
from app.models.device import Device
from app.models.subnet_group import SubnetBranch, SubnetGroup
from app.models.user import User
from app.schemas.alert import (
    ActiveAlertOut, AlarmSettingsIn, AlarmSettingsOut, AlertCountsOut, AlertDetailOut,
    AlertRuleCreate, AlertRuleOut, AlertRuleUpdate, SuppressionRuleIn, SuppressionRuleOut,
    SuppressionRuleTestIn,
)

router = APIRouter(prefix="/alerts", tags=["alerts"])
ADMIN = ["admin"]
CHANGE = ["admin", "operator"]
MAX_PAGE = 1000


def _csv(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [v.strip() for v in value.split(",") if v.strip()] or None


async def _redis():
    import redis.asyncio as aioredis
    from app.core.config import settings
    try:
        return aioredis.from_url(settings.REDIS_URL)
    except Exception:
        return None


async def _filtered(db: AsyncSession, user: User, *, states=None, severity=None, source=None,
                    device_id=None, group_id=None, search=None, start=None, end=None,
                    open_only: bool = False, top_level: bool = False):
    stmt = select(ActiveAlert)
    if open_only:
        stmt = stmt.where(ActiveAlert.resolved_at.is_(None))
    if states:
        stmt = stmt.where(ActiveAlert.state.in_(states))
    if severity:
        stmt = stmt.where(ActiveAlert.severity.in_([Severity.parse(s).value for s in severity]))
    if source:
        stmt = stmt.where(ActiveAlert.source.in_(source))
    if device_id is not None:
        stmt = stmt.where(ActiveAlert.device_id == device_id)
    if group_id is not None:
        members = (await load_membership(db)).get(group_id, set())
        stmt = stmt.where(ActiveAlert.device_id.in_(members or [-1]))
    if search:
        like = f"%{search.strip()}%"
        stmt = stmt.where(ActiveAlert.message.ilike(like))
    if start is not None:
        stmt = stmt.where(ActiveAlert.triggered_at >= start)
    if end is not None:
        stmt = stmt.where(ActiveAlert.triggered_at < end)
    if top_level:
        stmt = stmt.where(ActiveAlert.parent_alert_id.is_(None))
    scope = await allowed_device_ids(db, user)
    if scope is not None:
        stmt = stmt.where(ActiveAlert.device_id.in_(scope or [-1]))
    return stmt


async def _decorate(db: AsyncSession, rows) -> list[ActiveAlertOut]:
    """Device names, who acknowledged, why suppressed, children counts."""
    if not rows:
        return []
    dev_ids = {r.device_id for r in rows if r.device_id is not None}
    for r in rows:
        if (r.suppressed_by or "").startswith("flood:device:"):
            try:
                dev_ids.add(int(r.suppressed_by.rsplit(":", 1)[1]))
            except ValueError:
                pass
    parent_ids = {r.parent_alert_id for r in rows if r.parent_alert_id}
    parents = {}
    if parent_ids:
        parents = {p.id: p for p in (await db.execute(
            select(ActiveAlert).where(ActiveAlert.id.in_(parent_ids)))).scalars().all()}
        dev_ids |= {p.device_id for p in parents.values() if p.device_id is not None}
    devices = {d.id: d for d in (await db.execute(
        select(Device).where(Device.id.in_(dev_ids or [-1])))).scalars().all()}
    user_ids = {r.acknowledged_by for r in rows if r.acknowledged_by}
    user_ids |= {r.assignee_user_id for r in rows if r.assignee_user_id}
    from app.models.workflow import Team
    team_ids = {r.assignee_team_id for r in rows if r.assignee_team_id}
    teams = dict((await db.execute(select(Team.id, Team.name).where(
        Team.id.in_(team_ids)))).all()) if team_ids else {}
    now = datetime.now(timezone.utc)
    users = dict((await db.execute(select(User.id, User.username).where(
        User.id.in_(user_ids or [-1])))).all())
    rule_ids = set()
    for r in rows:
        if (r.suppressed_by or "").startswith("rule:"):
            try:
                rule_ids.add(int(r.suppressed_by.split(":", 1)[1]))
            except ValueError:
                pass
    rules = dict((await db.execute(select(SuppressionRule.id, SuppressionRule.name).where(
        SuppressionRule.id.in_(rule_ids or [-1])))).all())
    from app.models.maintenance import MaintenanceWindow
    window_ids = {int(r.suppressed_by.split(":", 1)[1]) for r in rows
                  if (r.suppressed_by or "").startswith("window:")
                  and r.suppressed_by.split(":", 1)[1].isdigit()}
    maint_names = dict((await db.execute(select(MaintenanceWindow.id, MaintenanceWindow.name)
                                         .where(MaintenanceWindow.id.in_(window_ids)))
                       ).all()) if window_ids else {}
    ids = [r.id for r in rows]
    children = dict((await db.execute(
        select(ActiveAlert.parent_alert_id, func.count()).where(
            ActiveAlert.parent_alert_id.in_(ids), ActiveAlert.resolved_at.is_(None))
        .group_by(ActiveAlert.parent_alert_id))).all())

    def reason(r) -> str | None:
        by = r.suppressed_by or ""
        if not by or r.state != "suppressed":
            return None
        if by == "window" or by.startswith("window:"):
            wid = by.split(":", 1)[1] if ":" in by else ""
            name = maint_names.get(int(wid)) if wid.isdigit() else None
            return f"Maintenance: {name}" if name else "Maintenance window"
        if by.startswith("rule:"):
            rid = int(by.split(":", 1)[1]) if by.split(":", 1)[1].isdigit() else None
            return f"Rule: {rules.get(rid, 'deleted rule')}"
        if by.startswith("parent:"):
            p = parents.get(r.parent_alert_id)
            dev = devices.get(p.device_id) if p else None
            return f"Parent down: {dev.label if dev else 'another device'}"
        if by.startswith("flood:device:"):
            try:
                dev = devices.get(int(by.rsplit(":", 1)[1]))
            except ValueError:
                dev = None
            return f"Alarm flood on {dev.label if dev else 'a device'}"
        if by == "flood:global":
            return "Estate-wide alarm flood"
        return by

    out = []
    for r in rows:
        o = ActiveAlertOut.model_validate(r)
        dev = devices.get(r.device_id)
        o.device_label = dev.label if dev else (
            None if r.device_id or r.source not in ("flood", "rule", "threshold")
            else "Whole estate")
        o.ip_address = dev.ip_address if dev else None
        o.acknowledged_by_name = users.get(r.acknowledged_by)
        o.assignee_name = users.get(r.assignee_user_id)
        o.team_name = teams.get(r.assignee_team_id)
        o.response_overdue = bool(r.resolved_at is None and r.acknowledged_at is None
                                  and r.response_due_at is not None and r.response_due_at < now)
        o.suppressed_reason = reason(r)
        o.children_count = children.get(r.id, 0)
        out.append(o)
    return out


# ── Lists ───────────────────────────────────────────────────────────────────

async def _workflow_filters(db, user, stmt, *, category=None, lifecycle=None, assigned=None,
                            overdue=False):
    """Category (4.3) and workflow (4.4) filters for the alarm lists."""
    from sqlalchemy import and_, or_
    cats = _csv(category)
    if cats:
        stmt = stmt.where(func.coalesce(ActiveAlert.category, "other").in_(cats))
    has_owner = or_(ActiveAlert.assignee_team_id.isnot(None),
                    ActiveAlert.assignee_user_id.isnot(None))
    conds = []
    for lc in _csv(lifecycle) or []:
        if lc == "new":
            conds.append(and_(~has_owner, ActiveAlert.acknowledged_at.is_(None)))
        elif lc == "acknowledged":
            conds.append(and_(~has_owner, ActiveAlert.acknowledged_at.isnot(None)))
        elif lc == "assigned":
            conds.append(has_owner)
    if conds:
        stmt = stmt.where(or_(*conds))
    if assigned == "unassigned":
        stmt = stmt.where(~has_owner)
    elif assigned == "me":
        from app.models.workflow import TeamMember
        teams = (await db.execute(select(TeamMember.team_id).where(
            TeamMember.user_id == user.id))).scalars().all()
        stmt = stmt.where(or_(ActiveAlert.assignee_user_id == user.id,
                              ActiveAlert.assignee_team_id.in_(teams or [-1])))
    if overdue:
        stmt = stmt.where(ActiveAlert.overdue_at.isnot(None))
    return stmt


@router.get("/active", response_model=list[ActiveAlertOut])
async def list_active_alerts(
    # Annotated, so a direct call (tests, other routes) gets plain defaults.
    state: Annotated[str, Query(description="active, suppressed, or both comma-separated")] = "active",
    severity: Annotated[str | None, Query()] = None,
    source: Annotated[str | None, Query()] = None,
    device_id: Annotated[int | None, Query()] = None,
    group_id: Annotated[int | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    include_children: Annotated[bool, Query(description="Also list alarms folded under another")] = False,
    category: Annotated[str | None, Query(description="Event categories, comma-separated")] = None,
    lifecycle: Annotated[str | None, Query(description="new, acknowledged, assigned")] = None,
    assigned: Annotated[str | None, Query(pattern="^(me|unassigned)$")] = None,
    overdue: Annotated[bool, Query()] = False,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    """Open alarms, most severe and newest first. By default only active
    ones that are not folded under a root cause."""
    states = [s for s in (_csv(state) or ["active"]) if s in ("active", "suppressed")]
    if not states:
        raise HTTPException(422, detail="state must be active and/or suppressed")
    stmt = await _filtered(db, user, states=states, severity=_csv(severity), source=_csv(source),
                           device_id=device_id, group_id=group_id, search=q, open_only=True,
                           top_level=not include_children and states == ["active"])
    stmt = await _workflow_filters(db, user, stmt, category=category, lifecycle=lifecycle,
                                   assigned=assigned, overdue=overdue)
    rank = case({"critical": 0, "major": 1, "minor": 2, "warning": 3},
                value=ActiveAlert.severity, else_=4)
    rows = (await db.execute(stmt.order_by(rank, ActiveAlert.triggered_at.desc())
                             .limit(MAX_PAGE))).scalars().all()
    return await _decorate(db, rows)


@router.get("/all", response_model=list[ActiveAlertOut])
async def list_all_alerts(
    response: Response,
    state: str | None = Query(None),
    severity: str | None = Query(None),
    source: str | None = Query(None),
    device_id: int | None = Query(None),
    group_id: int | None = Query(None),
    q: str | None = Query(None, max_length=200),
    start: datetime | None = Query(None),
    end: datetime | None = Query(None),
    limit: int = Query(200, ge=1, le=MAX_PAGE),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    """History: every alarm, newest first, with the reason anything was
    suppressed. The total is in the X-Total-Count header."""
    stmt = await _filtered(db, user, states=_csv(state), severity=_csv(severity),
                           source=_csv(source), device_id=device_id, group_id=group_id,
                           search=q, start=start, end=end)
    total = (await db.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    response.headers["X-Total-Count"] = str(total)
    rows = (await db.execute(stmt.order_by(ActiveAlert.triggered_at.desc(), ActiveAlert.id.desc())
                             .limit(limit).offset(offset))).scalars().all()
    return await _decorate(db, rows)


@router.get("/counts", response_model=AlertCountsOut)
async def alert_counts(
    device_id: int | None = Query(None),
    group_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(OPERATIONS_ROLES)),
):
    stmt = await _filtered(db, user, open_only=True, device_id=device_id, group_id=group_id)
    sub = stmt.subquery()
    rows = (await db.execute(select(sub.c.state, sub.c.severity,
                                    sub.c.acknowledged_at.is_not(None), func.count())
                             .group_by(sub.c.state, sub.c.severity,
                                       sub.c.acknowledged_at.is_not(None)))).all()
    by_sev: Counter = Counter()
    active = suppressed = acked = 0
    for state, sev, is_acked, n in rows:
        if state == "active":
            active += n
            by_sev[sev] += n
            acked += n if is_acked else 0
        elif state == "suppressed":
            suppressed += n
    return AlertCountsOut(active=active, suppressed=suppressed, acknowledged=acked,
                          by_severity={s: by_sev.get(s, 0) for s in
                                       ("critical", "major", "minor", "warning")})


# ── Suppression rules ───────────────────────────────────────────────────────

async def _rule_out(db: AsyncSession, rules) -> list[SuppressionRuleOut]:
    groups = dict((await db.execute(select(SubnetGroup.id, SubnetGroup.name))).all())
    branches = dict((await db.execute(select(SubnetBranch.id, SubnetBranch.name))).all())
    dev_ids = [r.scope_id for r in rules if r.scope_type == "device"]
    devices = {d.id: d.label for d in (await db.execute(
        select(Device).where(Device.id.in_(dev_ids or [-1])))).scalars().all()}
    dropped = {}
    client = await _redis()
    if client is not None:
        try:
            for r in rules:
                if r.action == "drop":
                    v = await client.get(f"alarm:dropped:{r.id}")
                    dropped[r.id] = int(v or 0)
        except Exception:
            pass
        finally:
            await client.aclose()
    now = datetime.now(timezone.utc)
    out = []
    for r in rules:
        o = SuppressionRuleOut.model_validate(r)
        o.scope_label = {"all": "All devices",
                         "group": f"Group: {groups.get(r.scope_id, r.scope_id)}",
                         "branch": f"Branch: {branches.get(r.scope_id, r.scope_id)}",
                         "device": devices.get(r.scope_id, f"Device #{r.scope_id}")}[r.scope_type]
        o.in_force = RuleDef.from_row(r).in_force(now)
        o.dropped = dropped.get(r.id, 0)
        out.append(o)
    return out


async def _check_rule_scope(db: AsyncSession, body: SuppressionRuleIn) -> None:
    model = {"group": SubnetGroup, "branch": SubnetBranch, "device": Device}.get(body.scope_type)
    if model is not None and await db.get(model, body.scope_id) is None:
        raise HTTPException(404, detail=f"{body.scope_type.title()} not found")


def _apply_rule(rule: SuppressionRule, body: SuppressionRuleIn) -> None:
    for f in ("name", "enabled", "scope_type", "scope_id", "severities", "sources",
              "metric_names", "message_regex", "starts_at", "ends_at", "action", "comment"):
        setattr(rule, f, getattr(body, f))
    rule.name = rule.name.strip()


@router.get("/suppression-rules", response_model=list[SuppressionRuleOut])
async def list_rules_suppression(db: AsyncSession = Depends(get_db),
                                 _: User = Depends(require_role(ADMIN))):
    rows = (await db.execute(select(SuppressionRule).order_by(SuppressionRule.id))).scalars().all()
    return await _rule_out(db, rows)


@router.post("/suppression-rules", response_model=SuppressionRuleOut,
             status_code=status.HTTP_201_CREATED)
async def create_suppression_rule(body: SuppressionRuleIn, db: AsyncSession = Depends(get_db),
                                  user: User = Depends(require_role(ADMIN))):
    await _check_rule_scope(db, body)
    rule = SuppressionRule(created_by=user.id)
    _apply_rule(rule, body)
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    await notify_config_changed()
    return (await _rule_out(db, [rule]))[0]


@router.put("/suppression-rules/{rule_id}", response_model=SuppressionRuleOut)
async def update_suppression_rule(rule_id: int, body: SuppressionRuleIn,
                                  db: AsyncSession = Depends(get_db),
                                  _: User = Depends(require_role(ADMIN))):
    rule = await db.get(SuppressionRule, rule_id)
    if rule is None:
        raise HTTPException(404, detail="Rule not found")
    await _check_rule_scope(db, body)
    _apply_rule(rule, body)
    await db.commit()
    await db.refresh(rule)
    await notify_config_changed()
    return (await _rule_out(db, [rule]))[0]


@router.delete("/suppression-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_suppression_rule(rule_id: int, db: AsyncSession = Depends(get_db),
                                  _: User = Depends(require_role(ADMIN))):
    """Alarms the rule was hiding are released by the pipeline's next sweep."""
    rule = await db.get(SuppressionRule, rule_id)
    if rule is None:
        raise HTTPException(404, detail="Rule not found")
    await db.delete(rule)
    await db.commit()
    await notify_config_changed()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/suppression-rules/test")
async def test_suppression_rule(body: SuppressionRuleTestIn, db: AsyncSession = Depends(get_db),
                                _: User = Depends(require_role(ADMIN))):
    """How many alarms of the last `days` this rule would have matched.

    Matched against each alarm as it was raised (its first time), so a
    validity window is checked against when the alarm happened.
    """
    from app.alarms.pipeline import _load_scopes
    rule = RuleDef(
        id=0, name=body.name, scope_type=body.scope_type, scope_id=body.scope_id,
        severities=frozenset(body.severities) if body.severities else None,
        sources=frozenset(body.sources) if body.sources else None,
        metric_names=frozenset(body.metric_names) if body.metric_names else None,
        pattern=compile_pattern(body.message_regex) if body.message_regex else None,
        starts_at=body.starts_at, ends_at=body.ends_at, action=body.action, enabled=True)
    since = datetime.now(timezone.utc) - timedelta(days=body.days)
    rows = (await db.execute(select(ActiveAlert).where(
        ActiveAlert.triggered_at >= since, ActiveAlert.source != "flood"))).scalars().all()
    scopes = await _load_scopes(db) if body.scope_type in ("group", "branch") else {}
    matched = [r for r in rows if rule.matches(
        device_id=r.device_id, severity=r.severity, source=r.source, metric_name=r.metric_name,
        message=r.message, at=r.first_seen_at or r.triggered_at, scope=scopes.get(r.device_id))]
    sample = await _decorate(db, sorted(matched, key=lambda r: r.triggered_at, reverse=True)[:10])
    return {
        "days": body.days, "total": len(rows), "matched": len(matched),
        "occurrences": sum(r.count or 1 for r in matched),
        "by_severity": dict(Counter(r.severity for r in matched)),
        "devices": len({r.device_id for r in matched}),
        "sample": [s.model_dump(mode="json") for s in sample],
    }


# ── Settings ────────────────────────────────────────────────────────────────

@router.get("/settings", response_model=AlarmSettingsOut)
async def get_settings(db: AsyncSession = Depends(get_db),
                       _: User = Depends(require_role(ADMIN))):
    row = await db.get(AlarmSettings, 1)
    if row is None:
        row = AlarmSettings(id=1)
        db.add(row)
        await db.commit()
        await db.refresh(row)
    return row


@router.put("/settings", response_model=AlarmSettingsOut)
async def update_settings(body: AlarmSettingsIn, db: AsyncSession = Depends(get_db),
                          user: User = Depends(require_role(ADMIN))):
    row = await db.get(AlarmSettings, 1)
    if row is None:
        row = AlarmSettings(id=1)
        db.add(row)
    data = body.model_dump(by_alias=True)
    data["hold_overrides"] = {k: {"raise": v["raise"], "clear": v["clear"]}
                              for k, v in data["hold_overrides"].items()
                              if k not in ("syslog", "trap", "flood")}
    for k, v in data.items():
        setattr(row, k, v)
    row.updated_by = user.id
    await db.commit()
    await db.refresh(row)
    await notify_config_changed()
    return row


# ── Legacy alert rules (read-only in the UI; see Thresholds) ───────────────

@router.get("/rules", response_model=list[AlertRuleOut])
async def list_rules(
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(OPERATIONS_ROLES)),
):
    result = await db.execute(select(AlertRule).order_by(AlertRule.id))
    return result.scalars().all()


@router.post("/rules", response_model=AlertRuleOut, status_code=status.HTTP_201_CREATED)
async def create_rule(
    body: AlertRuleCreate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(["admin"])),
):
    rule = AlertRule(**body.model_dump())
    db.add(rule)
    await db.commit()
    await db.refresh(rule)
    return rule


@router.put("/rules/{rule_id}", response_model=AlertRuleOut)
async def update_rule(
    rule_id: int,
    body: AlertRuleUpdate,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(["admin"])),
):
    result = await db.execute(select(AlertRule).where(AlertRule.id == rule_id))
    rule = result.scalar_one_or_none()
    if not rule:
        raise HTTPException(status_code=404, detail="Rule not found")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(rule, field, value)
    await db.commit()
    await db.refresh(rule)
    return rule


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(
    rule_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(["admin"])),
):
    result = await db.execute(select(AlertRule).where(AlertRule.id == rule_id))
    rule = result.scalar_one_or_none()
    if not rule:
        raise HTTPException(status_code=404, detail="Rule not found")
    await db.delete(rule)
    await db.commit()


# ── One alarm ───────────────────────────────────────────────────────────────

async def _one(db: AsyncSession, user: User, alert_id: int) -> ActiveAlert:
    alert = await db.get(ActiveAlert, alert_id)
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    scope = await allowed_device_ids(db, user)
    if scope is not None and alert.device_id not in scope:
        raise HTTPException(status_code=404, detail="Alert not found")
    return alert


async def _ensure_change(db: AsyncSession, user: User, alert: ActiveAlert) -> None:
    if alert.device_id is not None:
        await ensure_can_change(db, user, alert.device_id)
    elif user.role != "admin" or user.restricted:
        raise HTTPException(403, detail="Only an administrator can change estate-wide alarms")


@router.get("/{alert_id}", response_model=AlertDetailOut)
async def get_alert(alert_id: int, db: AsyncSession = Depends(get_db),
                    user: User = Depends(require_role(OPERATIONS_ROLES))):
    """One alarm with what is folded under it and what it is folded under."""
    alert = await _one(db, user, alert_id)
    kids = (await db.execute(select(ActiveAlert).where(ActiveAlert.parent_alert_id == alert.id)
                             .order_by(ActiveAlert.resolved_at.is_(None).desc(),
                                       ActiveAlert.triggered_at.desc()).limit(MAX_PAGE))
            ).scalars().all()
    parent = await db.get(ActiveAlert, alert.parent_alert_id) if alert.parent_alert_id else None
    decorated = await _decorate(db, [alert, *kids] + ([parent] if parent else []))
    out = AlertDetailOut(**decorated[0].model_dump())
    out.children = decorated[1:1 + len(kids)]
    out.parent = decorated[-1] if parent else None
    return out


@router.post("/acknowledge/{alert_id}", response_model=ActiveAlertOut)
@router.post("/{alert_id}/acknowledge", response_model=ActiveAlertOut)
async def acknowledge_alert(
    alert_id: int,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(require_role(CHANGE)),
):
    """Take ownership. The alarm stays open until its condition clears or
    someone clears it (decision 18)."""
    alert = await _one(db, user, alert_id)
    await _ensure_change(db, user, alert)
    if alert.resolved_at is not None:
        raise HTTPException(409, detail="This alarm is already cleared")
    alert.acknowledged_at = datetime.now(timezone.utc)
    alert.acknowledged_by = user.id
    await workflow.add_activity(db, alert.id, "acknowledged", user=user,
                                at=alert.acknowledged_at)
    await db.commit()
    await db.refresh(alert)
    return (await _decorate(db, [alert]))[0]


@router.post("/{alert_id}/unacknowledge", response_model=ActiveAlertOut)
async def unacknowledge_alert(alert_id: int, db: AsyncSession = Depends(get_db),
                              user: User = Depends(require_role(CHANGE))):
    alert = await _one(db, user, alert_id)
    await _ensure_change(db, user, alert)
    alert.acknowledged_at = None
    alert.acknowledged_by = None
    await workflow.add_activity(db, alert.id, "unacknowledged", user=user)
    await db.commit()
    await db.refresh(alert)
    return (await _decorate(db, [alert]))[0]


@router.post("/{alert_id}/clear", response_model=ActiveAlertOut)
async def clear_alert(alert_id: int, db: AsyncSession = Depends(get_db),
                      user: User = Depends(require_role(CHANGE))):
    """Close an alarm by hand. If its condition still holds, the source
    raises it again on its next change."""
    alert = await _one(db, user, alert_id)
    await _ensure_change(db, user, alert)
    if alert.resolved_at is not None:
        raise HTTPException(409, detail="This alarm is already cleared")
    client = await _redis()
    try:
        await get_pipeline().close_by_hand(alert.id, datetime.now(timezone.utc),
                                           session=db, redis=client)
        await workflow.add_activity(db, alert.id, "cleared_by_hand", user=user)
        await db.commit()
    finally:
        if client is not None:
            await client.aclose()
    await db.refresh(alert)
    return (await _decorate(db, [alert]))[0]


@router.post("/{alert_id}/unsuppress", response_model=ActiveAlertOut)
async def unsuppress_alert(alert_id: int, db: AsyncSession = Depends(get_db),
                           user: User = Depends(require_role(CHANGE))):
    """Show one suppressed alarm as active."""
    alert = await _one(db, user, alert_id)
    await _ensure_change(db, user, alert)
    if alert.resolved_at is not None or alert.state != "suppressed":
        raise HTTPException(409, detail="This alarm is not suppressed")
    was = alert.suppressed_by
    label = (await _decorate(db, [alert]))[0]
    client = await _redis()
    try:
        await get_pipeline().release(alert.id, session=db, redis=client)
        await audit.record(db, "alarm.unsuppress", object_type="alert",
                           object_id=str(alert.id), object_label=alert.message[:255],
                           detail={"was": was, "reason": label.suppressed_reason,
                                   "device_id": alert.device_id})
        await db.commit()
    finally:
        if client is not None:
            await client.aclose()
    await db.refresh(alert)
    return (await _decorate(db, [alert]))[0]


@router.delete("/{alert_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_alert(
    alert_id: int,
    db: AsyncSession = Depends(get_db),
    _: User = Depends(require_role(["admin"])),
):
    result = await db.execute(select(ActiveAlert).where(ActiveAlert.id == alert_id))
    alert = result.scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    await db.delete(alert)
    await db.commit()


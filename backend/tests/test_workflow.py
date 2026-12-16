"""Alarm workflow (Task 4.4, RFP #16, #11): teams, assignment rules,
impact-based deadlines, overdue tracking, stakeholder records (no
delivery), the new → acknowledged → assigned → resolved lifecycle, audit."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.alarms import workflow as WF
from app.api.deps import get_current_user
from app.api.routes import alerts as alert_routes
from app.api.routes import workflow as routes
from app.core import realtime
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.active_alert import ActiveAlert
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.user import User
from app.models.workflow import AlarmActivity, AssignmentRule, StakeholderRule, Team, TeamMember

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture
def pubs(monkeypatch):
    seen = []

    async def publish(redis, ev):
        seen.append(ev)
        return True
    monkeypatch.setattr(realtime, "publish", publish)

    async def none():
        return None
    monkeypatch.setattr(routes, "redis_client", none)
    return seen


@pytest.fixture
def estate(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="w-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="w-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            boss = User(username="w-boss", role="auditor", is_active=True,
                        hashed_password=hash_password("Boss-pass-1"))
            core = Device(ip_address="10.6.0.1", hostname="core", status="up", is_critical=True)
            edge = Device(ip_address="10.6.0.2", hostname="edge", status="up")
            db.add_all([admin, op, boss, core, edge])
            await db.flush()
            noc = Team(name="NOC")
            noc.members = [TeamMember(user_id=op.id, role="lead")]
            db.add(noc)
            await db.flush()
            db.add_all([
                AssignmentRule(name="availability to NOC", priority=10, scope_type="all",
                               sources=["availability"], team_id=noc.id),
                AssignmentRule(name="catch-all", priority=50, scope_type="all",
                               severities=["minor", "warning"], user_id=admin.id,
                               set_impact="low"),
                StakeholderRule(name="boss hears of critical", scope_type="all",
                                severities=["critical"], on_events=["raised", "overdue"],
                                user_id=boss.id),
                StakeholderRule(name="NOC on resolve", scope_type="critical",
                                on_events=["resolved"], team_id=noc.id),
            ])
            await db.commit()
            for o in (admin, op, boss):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, boss=boss, core=core.id, edge=edge.id,
                                   noc=noc.id)
    return run(go())


def alarm(run, device_id, severity="major", source="availability", at=NOW, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            a = ActiveAlert(device_id=device_id, severity=severity, source=source,
                            message=f"{source} {severity}", triggered_at=at, state="active",
                            dedup_key=f"{source}:{device_id}:{severity}:{at.timestamp()}", **kw)
            db.add(a)
            await db.commit()
            return a.id
    return run(go())


def get(run, aid):
    async def go():
        async with AsyncSessionLocal() as db:
            return await db.get(ActiveAlert, aid)
    return run(go())


def activity(run, aid):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(AlarmActivity).where(
                AlarmActivity.alert_id == aid).order_by(AlarmActivity.id))).scalars().all()
    return run(go())


def test_enrich_assigns_sets_impact_deadlines_and_records_stakeholders(run, estate, pubs):
    a1 = alarm(run, estate.core, "critical")
    a2 = alarm(run, estate.edge, "warning", source="threshold")
    assert run(WF.enrich_ids([a1, a2])) == 2
    one, two = get(run, a1), get(run, a2)
    # Critical device -> high impact; critical/high -> 15 min response, 4 h resolution.
    assert (one.impact, one.assignee_team_id, one.lifecycle) == ("high", estate.noc, "assigned")
    assert one.response_due_at == NOW + timedelta(minutes=15)
    assert one.due_at == NOW + timedelta(hours=4)
    # The catch-all sets low impact: warning/low -> 16 h response, 8 days resolution.
    assert (two.impact, two.assignee_user_id) == ("low", estate.admin.id)
    assert two.due_at == NOW + timedelta(minutes=2880 * 4)
    kinds = [(x.kind, x.actor) for x in activity(run, a1)]
    assert kinds == [("raised", "system"), ("stakeholders", "system"), ("assigned", "system")]
    who = activity(run, a1)[1].detail
    assert who["users"] == [estate.boss.id] and who["event"] == "raised"
    assert "not sent" in who["delivery"]
    assert run(WF.enrich_ids([a1])) == 0                    # once only
    assert {p.change for p in pubs if isinstance(p, realtime.WorkflowEvent)} == {"enriched"}


def test_sweep_flags_overdue_and_records_resolution(run, estate, pubs):
    late = alarm(run, estate.core, "critical", at=NOW - timedelta(hours=5))
    ok = alarm(run, estate.edge, "major", at=NOW - timedelta(minutes=10))
    s = run(WF.sweep(at=NOW))
    assert s["enriched"] == 2 and s["overdue"] == 1 and s["response_overdue"] == 1
    a = get(run, late)
    assert a.overdue_at == NOW
    kinds = [x.kind for x in activity(run, late)]
    assert kinds.count("stakeholders") == 2 and "overdue" in kinds and "response_overdue" in kinds
    assert run(WF.sweep(at=NOW + timedelta(minutes=1)))["overdue"] == 0   # flagged once

    async def resolve():
        async with AsyncSessionLocal() as db:
            for aid in (late, ok):
                x = await db.get(ActiveAlert, aid)
                x.resolved_at, x.state, x.cleared_reason = NOW + timedelta(minutes=2), "cleared", "condition"
            await db.commit()
    run(resolve())
    s = run(WF.sweep(at=NOW + timedelta(minutes=3)))
    assert s["resolved"] == 2
    res = {aid: [x for x in activity(run, aid) if x.kind == "resolved"][0].detail
           for aid in (late, ok)}
    assert res[late]["met_deadline"] is False and res[late]["late_by_seconds"] == 3720
    assert res[ok]["met_deadline"] is True
    assert get(run, late).lifecycle == "resolved"
    # The NOC hears of the critical device's alarm resolving.
    last = [x for x in activity(run, late) if x.kind == "stakeholders"][-1].detail
    assert last["event"] == "resolved" and last["teams"] == [estate.noc]


def test_alarms_from_before_the_workflow_are_left_alone(run, estate):
    old = alarm(run, estate.core, "critical", at=NOW - timedelta(days=2), workflow_at=NOW)
    s = run(WF.sweep(at=NOW))
    assert s == {"enriched": 0, "response_overdue": 0, "overdue": 0, "resolved": 0}
    a = get(run, old)
    assert (a.assignee_team_id, a.due_at, a.lifecycle) == (None, None, "new")


# ── API ────────────────────────────────────────────────────────────────────

def call(run, user, method, path, json=None):
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(alert_routes.router)
    from app import audit

    async def as_user():
        # What get_current_user does: bind the user as the audit actor.
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = as_user

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.request(method, path, json=json)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


def test_lifecycle_through_the_api_with_audit(run, estate, pubs):
    aid = alarm(run, estate.edge, "major", source="threshold")
    run(WF.enrich_ids([aid]))
    assert get(run, aid).lifecycle == "new"                 # no rule matched major threshold
    code, alerts = call(run, estate.op, "GET", "/alerts/active?lifecycle=new")
    assert [a["id"] for a in alerts] == [aid] and alerts[0]["impact"] == "medium"
    assert call(run, estate.op, "POST", f"/alerts/{aid}/acknowledge")[0] == 200
    assert get(run, aid).lifecycle == "acknowledged"
    # A person who is not in the team cannot be given the team's alarm.
    assert call(run, estate.op, "POST", f"/alerts/{aid}/assign",
                {"team_id": estate.noc, "user_id": estate.admin.id})[0] == 422
    code, st = call(run, estate.op, "POST", f"/alerts/{aid}/assign",
                    {"team_id": estate.noc, "user_id": estate.op.id, "note": "on it"})
    assert code == 200 and st["lifecycle"] == "assigned"
    code, mine = call(run, estate.op, "GET", "/alerts/active?assigned=me")
    assert [a["id"] for a in mine] == [aid] and mine[0]["team_name"] == "NOC"
    assert mine[0]["assignee_name"] == "w-op"
    code, st = call(run, estate.op, "POST", f"/alerts/{aid}/impact", {"impact": "high"})
    assert st["due_at"].startswith((NOW + timedelta(hours=8)).isoformat()[:16])
    assert call(run, estate.op, "POST", f"/alerts/{aid}/note", {"note": "rebooted"})[0] == 201
    assert call(run, estate.boss, "POST", f"/alerts/{aid}/note", {"note": "x"})[0] == 403
    code, tl = call(run, estate.boss, "GET", f"/alerts/{aid}/activity")
    assert [x["kind"] for x in tl] == ["raised", "acknowledged", "assigned", "impact", "note"]
    assert tl[2]["note"] == "on it" and tl[2]["actor"] == "w-op"
    code, q = call(run, estate.op, "GET", "/workflow/queue?mine=true")
    assert [a["id"] for a in q] == [aid]
    code, summ = call(run, estate.op, "GET", "/workflow/summary")
    assert summ["assigned"] == 1 and summ["mine"] == 1

    async def audited():
        async with AsyncSessionLocal() as db:
            return [(a.action, a.detail) for a in (await db.execute(select(AuditEvent).where(
                AuditEvent.object_type == "alert").order_by(AuditEvent.seq))).scalars().all()]
    actions = [a for a, _ in run(audited())]
    assert "alarm.note" in actions and actions.count("alert.update") >= 3


def test_settings_api_is_admin_only_and_validated(run, estate, pubs):
    rule = {"name": "net", "scope_type": "device", "scope_id": estate.core, "team_id": estate.noc,
            "severities": ["critical"], "priority": 5}
    assert call(run, estate.op, "POST", "/workflow/assignment-rules", rule)[0] == 403
    assert call(run, estate.admin, "POST", "/workflow/assignment-rules",
                {**rule, "team_id": None})[0] == 422
    assert call(run, estate.admin, "POST", "/workflow/assignment-rules",
                {**rule, "severities": ["urgent"]})[0] == 422
    code, made = call(run, estate.admin, "POST", "/workflow/assignment-rules", rule)
    assert code == 201 and made["scope_label"] == "Device: core" and made["team_name"] == "NOC"
    assert call(run, estate.admin, "POST", "/workflow/stakeholder-rules",
                {"name": "s", "user_id": estate.boss.id, "on_events": ["emailed"]})[0] == 422
    code, rows = call(run, estate.admin, "PUT", "/workflow/deadlines",
                      [{"severity": "critical", "impact": "high", "response_minutes": 5,
                        "resolution_minutes": 60}])
    assert code == 200 and rows[0]["response_minutes"] == 5 and len(rows) == 12
    assert call(run, estate.admin, "PUT", "/workflow/deadlines",
                [{"severity": "critical", "impact": "high", "response_minutes": 90,
                  "resolution_minutes": 60}])[0] == 422
    code, team = call(run, estate.admin, "PUT", f"/teams/{estate.noc}",
                      {"name": "NOC", "members": [{"user_id": estate.op.id, "role": "lead"},
                                                  {"user_id": estate.boss.id}]})
    assert code == 200 and [m["username"] for m in team["members"]] == ["w-op", "w-boss"]

"""Notification dispatch (Task 5.1, RFP #14, #22 without email/SMS, #11):
time-of-day routing, recipients and device access, pop-up and audio inboxes,
script / SNMP trap / webhook channels, escalation, throttling, retries,
idempotency, the API and its audit trail."""
import asyncio
import json
import os
import socket
import stat
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.api.deps import get_current_user
from app.api.routes import notifications as routes
from app.api.routes import ws as ws_routes
from app.core import realtime
from app.core.database import AsyncSessionLocal
from app.core.security import hash_password
from app.models.active_alert import ActiveAlert
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.notification import (
    NotificationChannel, NotificationInbox, NotificationLog, NotificationPolicy,
    NotificationPreference,
)
from app.models.user import User
from app.models.workflow import Team, TeamMember
from app.notify import channels as C
from app.notify import dispatcher as D
from app.notify import render as R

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
def hooks(monkeypatch):
    """Webhook deliveries recorded instead of sent; `fail` makes them fail."""
    sent = []
    state = {"fail": False}

    async def deliver(cfg, secret, ctx, recipients):
        if state["fail"]:
            raise C.DeliveryError("HTTP 503: down")
        sent.append((cfg["url"], secret, ctx["event"], ctx["step"], ctx["alarm_id"]))
        return {"status": 200}
    k = C.REGISTRY["webhook"]
    monkeypatch.setitem(C.REGISTRY, "webhook", C.Kind(
        k.key, k.label, True, k.validate, deliver, secret_label=k.secret_label))
    return SimpleNamespace(sent=sent, state=state)


@pytest.fixture
def estate(run, monkeypatch):
    # The outsider may see `edge` only (as a subnet-group grant would give).
    from app.core import access
    real = access.allowed_device_ids

    async def scoped(db, user, write=False):
        if user.username == "n-out":
            return {edge_id["id"]}
        return await real(db, user, write)
    monkeypatch.setattr(access, "allowed_device_ids", scoped)
    edge_id = {}

    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="n-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="n-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            quiet = User(username="n-quiet", role="operator", is_active=True,
                         hashed_password=hash_password("Quiet-pass-1"))
            # Restricted to a group that does not contain `core`.
            outsider = User(username="n-out", role="operator", is_active=True, device_scope="groups",
                            hashed_password=hash_password("Out-pass-1"))
            core = Device(ip_address="10.8.0.1", hostname="core", status="up", is_critical=True)
            edge = Device(ip_address="10.8.0.2", hostname="edge", status="up")
            db.add_all([admin, op, quiet, outsider, core, edge])
            await db.flush()
            noc = Team(name="NOC")
            noc.members = [TeamMember(user_id=op.id), TeamMember(user_id=quiet.id)]
            db.add(noc)
            db.add(NotificationPreference(user_id=quiet.id, muted=True))
            popup = NotificationChannel(name="pop", kind="popup", config=C.validate("popup", {}))
            audio = NotificationChannel(name="beep", kind="audio", config=C.validate("audio", {}))
            hook = NotificationChannel(name="itsm", kind="webhook", config=C.validate(
                "webhook", {"url": "https://itsm.example/hook"}))
            db.add_all([popup, audio, hook])
            await db.commit()
            edge_id["id"] = edge.id
            for o in (admin, op, quiet, outsider, popup, audio, hook):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, quiet=quiet, outsider=outsider,
                                   core=core.id, edge=edge.id, noc=noc.id, popup=popup.id,
                                   audio=audio.id, hook=hook.id)
    return run(go())


def policy(run, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            p = NotificationPolicy(**{"name": "p", "scope_type": "all", "on_events": ["raised"],
                                      "schedule": [], "user_ids": [], "team_ids": [],
                                      "steps": [], **kw})
            db.add(p)
            await db.commit()
            return p.id
    return run(go())


def alarm(run, device_id, severity="major", at=NOW, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            a = ActiveAlert(device_id=device_id, severity=severity, source="threshold",
                            message=f"cpu {severity} <b>&", triggered_at=at, state=kw.pop("state", "active"),
                            workflow_at=kw.pop("workflow_at", at),
                            dedup_key=f"t:{device_id}:{severity}:{at.timestamp()}", **kw)
            db.add(a)
            await db.commit()
            return a.id
    return run(go())


def rows(run, model, *where):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(model).where(*where).order_by(model.id))).scalars().all()
    return run(go())


def update_alarm(run, aid, **kw):
    async def go():
        async with AsyncSessionLocal() as db:
            a = await db.get(ActiveAlert, aid)
            for k, v in kw.items():
                setattr(a, k, v)
            await db.commit()
    run(go())


# ── Routing, templates ──────────────────────────────────────────────────────

def test_schedule_is_ist_and_crosses_midnight():
    night = R.validate_schedule([{"days": [0], "start": "22:00", "end": "06:00"}])
    mon_2330_ist = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)      # Mon 23:30 IST
    tue_0530_ist = datetime(2026, 12, 8, 0, 0, tzinfo=timezone.utc)       # Tue 05:30 IST
    tue_2330_ist = datetime(2026, 12, 8, 18, 0, tzinfo=timezone.utc)
    assert R.in_schedule(night, mon_2330_ist) and R.in_schedule(night, tue_0530_ist)
    assert not R.in_schedule(night, tue_2330_ist)
    office = R.validate_schedule([{"days": [0, 1, 2, 3, 4], "start": "09:00", "end": "18:00"}])
    assert R.in_schedule(office, datetime(2026, 12, 7, 4, 0, tzinfo=timezone.utc))   # 09:30
    assert not R.in_schedule(office, datetime(2026, 12, 12, 4, 0, tzinfo=timezone.utc))  # Sat
    assert R.in_schedule([], tue_2330_ist)
    assert R.in_schedule(R.validate_schedule([{"days": [1], "start": "20:00", "end": "24:00"}]),
                         tue_2330_ist)
    for bad in ({"days": [7]}, {"start": "25:00"}, {"start": "10:00", "end": "10:00"}):
        with pytest.raises(ValueError):
            R.validate_schedule([bad])


def test_templates_escape_for_json_and_xml():
    ctx = {"message": 'say "hi" <b>&', "SEVERITY": "MAJOR", "alarm_id": 3}
    body = R.render_json('{"text": "{message}", "id": "{alarm_id}", "x": "{unknown}"}', ctx)
    assert json.loads(body) == {"text": 'say "hi" <b>&', "id": "3", "x": "{unknown}"}
    assert R.render_xml("<m>{message}</m>", ctx) == "<m>say \"hi\" &lt;b&gt;&amp;</m>"
    assert "<alarm>" in R.render_xml(None, ctx)
    with pytest.raises(C.ConfigError):
        C.validate("webhook", {"url": "https://x", "template": '{"a": {message}}'})
    with pytest.raises(C.ConfigError):
        C.validate("webhook", {"url": "ftp://x"})
    for reserved in ("email", "sms"):
        assert C.REGISTRY[reserved].available is False
        with pytest.raises(C.ConfigError):
            C.validate(reserved, {})


# ── Dispatch ────────────────────────────────────────────────────────────────

def test_raised_alarm_goes_to_popup_audio_and_webhook_once(run, estate, pubs, hooks):
    policy(run, name="majors to NOC", severities=["major"], team_ids=[estate.noc],
           user_ids=[estate.outsider.id],
           steps=[{"delay_minutes": 0, "channel_ids": [estate.popup, estate.audio, estate.hook]}])
    aid = alarm(run, estate.core)
    out = run(D.dispatch_alert(aid, now=NOW))
    assert out == {"claimed": 3, "sent": 3, "failed": 0}
    logs = rows(run, NotificationLog)
    assert {(x.kind, x.status) for x in logs} == {("popup", "sent"), ("audio", "sent"),
                                                  ("webhook", "sent")}
    # The outsider cannot see `core`, so is not a recipient.
    assert all(estate.outsider.id not in x.recipients for x in logs)
    assert logs[0].detail["not_permitted"] == [estate.outsider.id]
    inbox = rows(run, NotificationInbox)
    popups = sorted(i.user_id for i in inbox if i.kind == "popup")
    assert popups == sorted([estate.op.id, estate.quiet.id])
    # Audio: per person and severity; `quiet` muted themselves.
    audio = [i for i in inbox if i.kind == "audio"]
    assert [(i.user_id, i.sound) for i in audio] == [(estate.op.id, "alarm")]
    assert inbox[0].title == "[MAJOR] core: raised"
    events = [p for p in pubs if isinstance(p, realtime.NotificationEvent)]
    assert {e.kind for e in events} == {"popup", "audio"}
    assert hooks.sent == [("https://itsm.example/hook", None, "raised", 0, aid)]
    # The listener and the sweep both seeing it changes nothing.
    assert run(D.dispatch_alert(aid, now=NOW + timedelta(seconds=5)))["claimed"] == 0
    assert run(D.sweep(now=NOW + timedelta(seconds=10)))["claimed"] == 0
    assert len(hooks.sent) == 1


def test_schedule_and_priority_route_by_time_of_day(run, estate, pubs, hooks):
    # Day policy for office hours only; the night policy catches the rest.
    policy(run, name="day", priority=10, stop_on_match=True,
           schedule=[{"days": list(range(7)), "start": "09:00", "end": "18:00"}],
           steps=[{"delay_minutes": 0, "channel_ids": [estate.hook]}])
    night = policy(run, name="night", priority=20,
                   steps=[{"delay_minutes": 0, "channel_ids": [estate.popup]}],
                   user_ids=[estate.op.id])
    day_t = datetime(2026, 12, 7, 5, 0, tzinfo=timezone.utc)      # 10:30 IST
    night_t = datetime(2026, 12, 7, 17, 0, tzinfo=timezone.utc)   # 22:30 IST
    a_day = alarm(run, estate.edge, at=day_t)
    a_night = alarm(run, estate.edge, at=night_t)
    run(D.dispatch_alert(a_day, now=day_t + timedelta(seconds=1)))
    run(D.dispatch_alert(a_night, now=night_t + timedelta(seconds=1)))
    got = {(x.alert_id, x.policy_id) for x in rows(run, NotificationLog)}
    assert (a_night, night) in got and len([g for g in got if g[0] == a_day]) == 1
    assert [g[1] for g in got if g[0] == a_day] != [night]       # stop_on_match


def test_throttle_escalation_retry_and_clear(run, estate, pubs, hooks):
    pid = policy(run, name="escalating", throttle_minutes=30, on_events=["raised", "cleared"],
                 user_ids=[estate.op.id],
                 steps=[{"delay_minutes": 0, "channel_ids": [estate.hook]},
                        {"delay_minutes": 10, "channel_ids": [estate.popup],
                         "user_ids": [estate.admin.id]}])
    first = alarm(run, estate.edge)
    second = alarm(run, estate.edge, severity="minor", at=NOW + timedelta(minutes=1))
    run(D.dispatch_alert(first, now=NOW))
    run(D.dispatch_alert(second, now=NOW + timedelta(minutes=1)))
    st = {x.alert_id: x.status for x in rows(run, NotificationLog)}
    assert st == {first: "sent", second: "throttled"}

    # 10 minutes on, still unacknowledged: step 1 goes to the admin's pop-up.
    s = run(D.sweep(now=NOW + timedelta(minutes=11)))
    assert s["claimed"] == 1
    esc = rows(run, NotificationLog, NotificationLog.step == 1)
    assert [(x.alert_id, x.kind, x.recipients) for x in esc] == [(first, "popup", [estate.admin.id])]
    # A throttled first notice does not escalate.
    assert not rows(run, NotificationLog, NotificationLog.alert_id == second,
                    NotificationLog.step == 1)

    # Clearing notifies; a failing webhook is retried after a minute.
    hooks.state["fail"] = True
    update_alarm(run, first, resolved_at=NOW + timedelta(minutes=12), state="cleared")
    run(D.dispatch_alert(first, now=NOW + timedelta(minutes=12)))
    [clr] = rows(run, NotificationLog, NotificationLog.event == "cleared")
    assert (clr.status, clr.attempts, clr.error) == ("failed", 1, "HTTP 503: down")
    assert clr.next_try_at == clr.next_try_at and clr.next_try_at is not None
    hooks.state["fail"] = False
    s = run(D.sweep(now=datetime.now(timezone.utc) + timedelta(minutes=2)))
    assert s["retried"] == 1
    [clr] = rows(run, NotificationLog, NotificationLog.event == "cleared")
    assert (clr.status, clr.attempts) == ("sent", 2)
    assert pid


def test_acknowledging_stops_escalation(run, estate, pubs, hooks):
    policy(run, name="esc", user_ids=[estate.op.id],
           steps=[{"delay_minutes": 0, "channel_ids": [estate.hook]},
                  {"delay_minutes": 5, "channel_ids": [estate.popup]}])
    aid = alarm(run, estate.edge)
    run(D.dispatch_alert(aid, now=NOW))
    update_alarm(run, aid, acknowledged_at=NOW + timedelta(minutes=2))
    run(D.sweep(now=NOW + timedelta(minutes=6)))
    assert [x.step for x in rows(run, NotificationLog)] == [0]


def test_suppressed_and_out_of_scope_alarms_are_not_notified(run, estate, pubs, hooks):
    policy(run, name="critical devices", scope_type="critical",
           steps=[{"delay_minutes": 0, "channel_ids": [estate.hook]}])
    run(D.dispatch_alert(alarm(run, estate.edge), now=NOW))
    run(D.dispatch_alert(alarm(run, estate.core, state="suppressed", at=NOW + timedelta(seconds=1)),
                         now=NOW + timedelta(seconds=2)))
    assert hooks.sent == []


# ── Script and SNMP trap channels ──────────────────────────────────────────

def test_script_runs_only_from_the_allow_list(run, tmp_path, monkeypatch):
    monkeypatch.setenv("NOTIFY_SCRIPT_DIR", str(tmp_path))
    out = tmp_path / "out.txt"
    script = tmp_path / "notify.sh"
    script.write_text(f'#!/bin/sh\necho "$1|$2|$NMS_DEVICE" > {out}\necho done\n')
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    slow = tmp_path / "slow.sh"
    slow.write_text("#!/bin/sh\nsleep 5\n")
    slow.chmod(slow.stat().st_mode | stat.S_IEXEC)
    (tmp_path / "not-exec.sh").write_text("#!/bin/sh\n")
    assert C.allowed_scripts() == ["notify.sh", "slow.sh"]
    with pytest.raises(C.ConfigError):
        C.validate("script", {"script": "../../bin/sh"})
    with pytest.raises(C.ConfigError):
        C.validate("script", {"script": "not-exec.sh"})
    cfg = C.validate("script", {"script": "notify.sh", "args": ["{SEVERITY}", "{message}; rm -rf /"]})
    res = run(C.REGISTRY["script"].deliver(cfg, None, {"SEVERITY": "MAJOR", "severity": "major",
                                                       "message": "x", "device": "core"}, []))
    assert res["exit_code"] == 0 and out.read_text().strip() == "MAJOR|x; rm -rf /|core"
    with pytest.raises(C.DeliveryError, match="timed out"):
        run(C.REGISTRY["script"].deliver(C.validate("script", {"script": "slow.sh",
                                                               "timeout_s": 1}), None, {}, []))


def test_snmp_v2c_trap_is_forwarded(run):
    from pyasn1.codec.ber import decoder
    from pysnmp.proto import api
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(5)
    port = sock.getsockname()[1]
    cfg = C.validate("snmp_trap", {"host": "127.0.0.1", "port": port})
    ctx = {"alarm_id": 42, "severity": "critical", "message": "core down", "device_ip": "10.8.0.1",
           "device": "core", "source": "availability", "event": "raised",
           "triggered_at": "2026-12-06 10:00:00 IST", "category": "availability"}
    res = run(C.REGISTRY["snmp_trap"].deliver(cfg, "trapsecret", ctx, []))
    data, _ = sock.recvfrom(65535)
    sock.close()
    mods = getattr(api, "PROTOCOL_MODULES", None) or api.protoModules
    pmod = mods[getattr(api, "SNMP_VERSION_2C", None) or api.protoVersion2c]
    msg, _ = decoder.decode(data, asn1Spec=pmod.Message())
    assert str(pmod.apiMessage.getCommunity(msg)) == "trapsecret"
    vbs = {str(o): v for o, v in pmod.apiTrapPDU.getVarBinds(pmod.apiMessage.getPDU(msg))}
    ent = C.NMS_ENTERPRISE_OID
    assert str(vbs["1.3.6.1.6.3.1.1.4.1.0"]) == f"{ent}.0.1"       # snmpTrapOID.0
    assert int(vbs[f"{ent}.1.1"]) == 42 and str(vbs[f"{ent}.1.3"]) == "core down"
    assert res["to"] == f"127.0.0.1:{port}"


# ── API and audit ───────────────────────────────────────────────────────────

def call(run, user, method, path, body=None):
    app = FastAPI()
    app.include_router(routes.router)
    from app import audit

    async def as_user():
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = as_user

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r = await client.request(method, path, json=body)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


def audit_rows(run, prefix):
    async def go():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(AuditEvent).where(
                AuditEvent.action.like(f"{prefix}%")).order_by(AuditEvent.seq))).scalars().all()
    return run(go())


def test_api_channels_policies_inbox_prefs_and_audit(run, estate, pubs, hooks):
    a, op = estate.admin, estate.op
    assert call(run, op, "GET", "/notifications/channels")[0] == 403
    code, reg = call(run, a, "GET", "/notifications/registry")
    assert {k["key"]: k["available"] for k in reg["kinds"]}["sms"] is False
    assert call(run, a, "POST", "/notifications/channels",
                {"name": "mail", "kind": "email", "config": {}})[0] == 422
    code, ch = call(run, a, "POST", "/notifications/channels",
                    {"name": "trap", "kind": "snmp_trap", "config": {"host": "192.0.2.9"},
                     "secret": "s3cret-community"})
    assert code == 201 and ch["has_secret"] and "secret" not in json.dumps(ch["config"])
    # Pop-up channels need people.
    code, err = call(run, a, "POST", "/notifications/policies",
                     {"name": "nobody", "steps": [{"channel_ids": [estate.popup]}]})
    assert code == 422 and "recipients" in err["detail"]
    code, p = call(run, a, "POST", "/notifications/policies", {
        "name": "nights", "user_ids": [op.id], "on_events": ["raised", "overdue"],
        "schedule": [{"days": [0, 1, 2, 3, 4, 5, 6], "start": "20:00", "end": "08:00"}],
        "steps": [{"channel_ids": [estate.popup]},
                  {"delay_minutes": 15, "channel_ids": [ch["id"]], "until": "cleared"}]})
    assert code == 201 and p["scope_label"] == "All devices"
    assert call(run, a, "DELETE", f"/notifications/channels/{ch['id']}")[0] == 409
    code, _ = call(run, a, "POST", "/notifications/policies", {
        "name": "bad", "user_ids": [op.id],
        "steps": [{"channel_ids": [estate.popup], "delay_minutes": 5}]})
    assert code == 422

    # Test a channel: the pop-up lands in the caller's own inbox.
    code, t = call(run, a, "POST", f"/notifications/channels/{estate.popup}/test")
    assert code == 200 and t["status"] == "sent"
    code, inbox = call(run, a, "GET", "/notifications/inbox")
    assert [i["title"] for i in inbox] == ["[MAJOR] Test device: test"]
    assert call(run, op, "GET", "/notifications/inbox")[1] == []
    assert call(run, a, "POST", "/notifications/inbox/ack", {"ids": [inbox[0]["id"]]})[1] == \
        {"acknowledged": 1}
    assert call(run, a, "GET", "/notifications/inbox")[1] == []

    code, prefs = call(run, op, "GET", "/notifications/preferences")
    assert prefs["audio"]["critical"]["sound"] == "siren" and prefs["muted"] is False
    code, prefs = call(run, op, "PUT", "/notifications/preferences",
                       {"muted": False, "audio": {"critical": {"sound": "bell", "volume": 0.3}}})
    assert prefs["audio"]["critical"] == {"enabled": True, "sound": "bell", "volume": 0.3}

    actions = [e.action for e in audit_rows(run, "notification")]
    assert "notification_channel.create" in actions and "notification_policy.create" in actions
    assert "notification.channel.test" in actions and "notification.popup.ack" in actions
    assert "notification_preference.create" in actions
    created = [e for e in audit_rows(run, "notification_channel.create")
               if e.object_label == "trap"][0]
    assert "s3cret" not in json.dumps(created.detail)


def test_live_feed_sends_personal_notices_only_to_their_people():
    ev = realtime.encode(realtime.NotificationEvent(user_ids=[3], kind="popup", severity="major",
                                                    alert_id=1, device_id=9))
    assert ws_routes._visible(ev, None, False, 3) is True
    assert ws_routes._visible(ev, None, False, 4) is False
    assert ws_routes._visible(ev, None, True, 3) is False         # auditors: status only
    syslog = json.dumps({"type": "syslog", "device_id": 9, "message": '"notification"'})
    assert ws_routes._visible(syslog, None, False, 4) is True

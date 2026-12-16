"""Diagnostics and syslog triage (Task 5.2, RFP #26, #27, #39): Telnet
console with role and audit checks, SNMP walk with a row cap, continuous
reachability monitor, syslog APP-NAME / MSGID / facility / OS filters and
saved filters."""
import asyncio
import json
import os
import shutil
import socket
import subprocess
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.api.deps import get_current_user
from app.api.routes import diagnostics, snmp, syslogs as syslog_routes, ws_ssh
from app.core.database import AsyncSessionLocal
from app.core.security import create_access_token, hash_password
from app.models.audit_event import AuditEvent
from app.models.device import Device
from app.models.syslog import Syslog
from app.models.user import User

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture
def people(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="d-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="d-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            aud = User(username="d-aud", role="auditor", is_active=True,
                       hashed_password=hash_password("Audi-pass-1"))
            lo = Device(ip_address="127.0.0.1", hostname="loopback", status="up",
                        os_info="Linux 6.8.0 (Ubuntu)", vendor="Linux")
            win = Device(ip_address="10.7.0.2", hostname="win", status="up",
                         os_info="Windows Server 2012 (build 9200)")
            sw = Device(ip_address="10.7.0.3", hostname="sw", status="up", vendor="Cisco",
                        os_info="Cisco IOS 15.2")
            db.add_all([admin, op, aud, lo, win, sw])
            await db.commit()
            for o in (admin, op, aud):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, aud=aud, lo=lo.id, win=win.id, sw=sw.id)
    return run(go())


def audit_actions(run, prefix):
    async def go():
        async with AsyncSessionLocal() as db:
            return [(e.action, e.outcome, e.detail) for e in (await db.execute(
                select(AuditEvent).where(AuditEvent.action.like(f"{prefix}%"))
                .order_by(AuditEvent.seq))).scalars()]
    return run(go())


# ── Telnet ──────────────────────────────────────────────────────────────────

def test_telnet_filter_answers_negotiation_and_strips_it():
    tf = ws_ssh.TelnetFilter(cols=80, rows=24)
    IAC, DO, WILL, SB, SE = 255, 253, 251, 250, 240
    text, reply = tf.feed(bytes([IAC, WILL, 1, IAC, DO, 31, IAC, DO, 39]) + b"login: ")
    assert text == b"login: "
    assert bytes([IAC, DO, 1]) in reply                             # let the device echo
    assert bytes([IAC, SB, 31, 0, 80, 0, 24, IAC, SE]) in reply     # window size
    assert bytes([IAC, 252, 39]) in reply                           # refuse NEW-ENVIRON
    # Split across reads, and a doubled IAC is a literal 0xFF.
    t1, _ = tf.feed(bytes([IAC]))
    t2, _ = tf.feed(bytes([IAC]) + b"x")
    assert t1 + t2 == b"\xffx"
    _, r = tf.feed(bytes([IAC, SB, 24, 1, IAC, SE]))
    assert r == bytes([IAC, SB, 24, 0]) + b"XTERM" + bytes([IAC, SE])
    assert ws_ssh.telnet_escape(b"a\xffb") == b"a\xff\xffb"


class FakeWS:
    """Enough of a Starlette WebSocket for the console handlers."""

    def __init__(self, first: dict, typed: list[str] | None = None):
        self.first, self.typed = first, list(typed or [])
        self.sent: list[str] = []
        self.closed = None
        self.headers = {"user-agent": "pytest"}
        self.client = SimpleNamespace(host="127.0.0.1")
        self.gate = asyncio.Event()

    async def accept(self):
        pass

    async def receive_json(self):
        return self.first

    async def receive_text(self):
        from fastapi import WebSocketDisconnect
        await self.gate.wait()
        if self.typed:
            await asyncio.sleep(0.2)
            return self.typed.pop(0)
        await asyncio.sleep(1.5)
        raise WebSocketDisconnect()

    async def send_text(self, t):
        self.sent.append(t)
        if "$ " in t:
            self.gate.set()

    async def close(self, code=1000, reason=""):
        self.closed = (code, reason)

    @property
    def output(self):
        return "".join(self.sent)


def test_telnet_session_logs_in_relays_and_is_audited(run, people, monkeypatch):
    seen = {}

    async def device(reader, writer):
        writer.write(bytes([255, 253, 31]) + b"Welcome\r\nlogin: ")
        await writer.drain()
        seen["neg"] = await reader.readexactly(12)       # IAC WILL NAWS, IAC SB NAWS w h IAC SE
        seen["user"] = (await reader.readline()).strip()
        writer.write(b"Password: ")
        await writer.drain()
        seen["pass"] = (await reader.readline()).strip()
        writer.write(b"router$ ")
        await writer.drain()
        seen["typed"] = await reader.readexactly(len("show ver\r"))
        writer.write(b"Version 1.0\r\n")
        await writer.drain()
        await asyncio.sleep(1)
        writer.close()

    async def go():
        server = await asyncio.start_server(device, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        ws = FakeWS({"token": create_access_token({"sub": "d-op"}), "ssh_user": "netops",
                     "ssh_pass": "pw\xff", "ssh_port": port}, typed=["show ver\r"])
        await asyncio.wait_for(ws_ssh.ws_telnet(ws, people.lo), 20)
        server.close()
        return ws
    ws = run(go())
    assert seen["user"] == b"netops" and seen["pass"] == b"pw\xc3\xbf"
    assert seen["typed"] == b"show ver\r"
    assert "Telnet (unencrypted)" in ws.output and "Version 1.0" in ws.output
    acts = audit_actions(run, "telnet.")
    assert [a for a, _, _ in acts] == ["telnet.session.open", "telnet.session.close"]
    assert acts[0][2]["username"] == "netops" and "pw" not in json.dumps(acts[0][2])
    assert acts[0][2]["protocol"] == "telnet" and acts[1][2]["duration_seconds"] >= 0


def test_telnet_is_refused_for_auditors_and_when_disabled(run, people, monkeypatch):
    ws = FakeWS({"token": create_access_token({"sub": "d-aud"})})
    run(ws_ssh.ws_telnet(ws, people.lo))
    assert ws.closed[0] == 4003
    monkeypatch.setenv("TELNET_ENABLED", "false")
    ws = FakeWS({"token": create_access_token({"sub": "d-op"})})
    run(ws_ssh.ws_telnet(ws, people.lo))
    assert "Telnet is turned off" in ws.output
    reasons = [(a, o, d["reason"]) for a, o, d in audit_actions(run, "telnet.")]
    assert reasons == [("telnet.session.denied", "denied", "role may not open shells"),
                       ("telnet.session.denied", "denied", "telnet is disabled on this server")]
    # SSH keeps its own default port and action names.
    assert ws_ssh._parse_port(None) == 22 and ws_ssh._parse_port(None, 23) == 23


# ── SNMP walk ───────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def snmp_agent(tmp_path_factory):
    """A real net-snmp agent on a free loopback port, if snmpd is installed."""
    if not shutil.which("snmpd"):
        pytest.skip("snmpd not installed")
    d = tmp_path_factory.mktemp("snmpd")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    conf = d / "snmpd.conf"
    conf.write_text("rocommunity walktest 127.0.0.1\nsysLocation pytest-lab\n")
    proc = subprocess.Popen(["snmpd", "-f", "-Lo", "-C", "-c", str(conf), "-r",
                             "-p", str(d / "pid"), f"udp:127.0.0.1:{port}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)
    if proc.poll() is not None:
        pytest.skip("snmpd did not start")
    yield port
    proc.terminate()
    proc.wait(5)


def test_walk_streams_a_subtree_and_stops_at_its_end(run, snmp_agent):
    async def go(oid, **kw):
        return [r async for r in snmp.walk_rows("127.0.0.1", oid, "walktest", port=snmp_agent,
                                                **kw)]
    rows = run(go("1.3.6.1.2.1.1", bulk=True, max_rows=1000))
    done = rows[-1]
    assert done["done"] and not done["truncated"] and done["error"] is None
    oids = [r["oid"] for r in rows[:-1]]
    assert oids and all(o.startswith("1.3.6.1.2.1.1.") for o in oids)
    assert {"oid": "1.3.6.1.2.1.1.6.0", "type": "OctetString", "value": "pytest-lab"} in rows
    assert done["rows"] == len(oids)
    capped = run(go("1.3.6.1.2.1", bulk=False, max_rows=5))
    assert len(capped) == 6 and capped[-1]["truncated"] is True
    wrong = run(go("1.3.6.1.2.1.1", bulk=True, max_rows=10))
    assert wrong[-1]["rows"] == len(wrong) - 1


def test_walk_endpoint_checks_input_scope_and_audits(run, people, monkeypatch):
    async def fake_rows(ip, oid, community, **kw):
        yield {"oid": oid + ".1.0", "type": "OctetString", "value": "x"}
        yield {"done": True, "rows": 1, "truncated": False, "error": None, "seconds": 0}
    monkeypatch.setattr(snmp, "walk_rows", fake_rows)
    app = FastAPI()
    app.include_router(snmp.router)

    def as_(user):
        from app import audit

        async def dep():
            audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
            return user
        return dep

    async def go(user, qs):
        app.dependency_overrides[get_current_user] = as_(user)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://t") as c:
            r = await c.get("/snmp/walk?" + qs)
            return r.status_code, r.text
    code, body = run(go(people.op, "ip=127.0.0.1&oid=1.3.6.1.2.1.1&community=c&max_rows=50"))
    lines = [json.loads(x) for x in body.splitlines()]
    assert code == 200 and lines[0]["oid"] == "1.3.6.1.2.1.1.1.0" and lines[-1]["done"]
    assert run(go(people.op, "ip=127.0.0.1&oid=sysDescr"))[0] == 400
    assert run(go(people.op, "ip=127.0.0.1&max_rows=10001"))[0] == 422
    assert run(go(people.aud, "ip=127.0.0.1"))[0] == 403
    [(act, _, detail)] = audit_actions(run, "snmp.")
    assert act == "snmp.walk" and detail["oid"] == "1.3.6.1.2.1.1" and "community" not in detail


# ── Reachability monitor ────────────────────────────────────────────────────

def test_reachability_stats_loss_and_jitter():
    p = diagnostics.parse_ping_line
    st = diagnostics.ReachStats()
    for line in ["[1796552320.1] 64 bytes from 10.0.0.1: icmp_seq=1 ttl=64 time=10.0 ms",
                 "[1796552321.1] no answer yet for icmp_seq=2",
                 "[1796552322.1] 64 bytes from 10.0.0.1: icmp_seq=3 ttl=64 time=14.0 ms",
                 "[1796552323.1] 64 bytes from 10.0.0.1: icmp_seq=4 ttl=64 time=11.0 ms",
                 "PING 10.0.0.1 (10.0.0.1) 56(84) bytes of data."]:
        s = p(line)
        if s:
            st.add(s)
    st.transmitted = 5                     # the fifth went unanswered at the deadline
    assert st.summary() == {"sent": 5, "received": 3, "loss_pct": 40.0, "rtt_min_ms": 10.0,
                            "rtt_avg_ms": 11.667, "rtt_max_ms": 14.0, "jitter_ms": 3.5}
    # A late reply wins over the earlier "no answer yet".
    st.add({"seq": 2, "at": "x", "rtt_ms": 12.0})
    assert st.summary()["received"] == 4


def test_monitor_streams_samples_and_a_summary(run):
    async def go():
        argv = ["ping", "-n", "-D", "-O", "-i", "0.5", "-W", "1", "-w", "2", "127.0.0.1"]
        return [json.loads(c) async for c in diagnostics._monitor(argv, 2)]
    out = run(go())
    samples, done = out[:-1], out[-1]
    assert len(samples) >= 3 and all(s["rtt_ms"] is not None for s in samples)
    assert done["done"] and done["loss_pct"] == 0.0 and done["jitter_ms"] is not None


# ── Syslog triage ───────────────────────────────────────────────────────────

def test_receiver_parses_app_name_and_msgid(run, people):
    import syslog_receiver as R
    p = lambda b: R.parse_syslog(b, "10.7.0.3")  # noqa: E731
    r5 = p(b'<86>1 2026-12-06T10:00:00Z sw sshd 812 AUTH-FAIL [meta x="1"] Failed password')
    assert (r5["facility"], r5["app_name"], r5["msgid"], r5["message"]) == (
        10, "sshd", "AUTH-FAIL", "Failed password")
    cisco = p(b"<187>123: *Mar 1 00:00:00: %LINK-3-UPDOWN: Interface Gi0/1, changed state to down")
    assert (cisco["app_name"], cisco["msgid"], cisco["severity_num"]) == ("LINK", "LINK-3-UPDOWN", 3)
    tag = p(b"<13>Dec  6 10:00:00 host1 crond[99]: job done")
    assert (tag["app_name"], tag["msgid"]) == ("crond", None)

    R._cache_expiry = 0
    run(R.process_syslog("10.7.0.3", r5, None))
    async def stored():
        async with AsyncSessionLocal() as db:
            return (await db.execute(select(Syslog))).scalars().all()
    [row] = run(stored())
    assert (row.app_name, row.msgid, row.facility) == ("sshd", "AUTH-FAIL", 10)


def _seed_syslogs(run, people):
    async def go():
        async with AsyncSessionLocal() as db:
            db.add_all([
                Syslog(timestamp=NOW - timedelta(minutes=1), device_id=people.sw, facility=23,
                       severity="error", message="%LINK-3-UPDOWN: Gi0/1 down",
                       app_name="LINK", msgid="LINK-3-UPDOWN"),
                Syslog(timestamp=NOW - timedelta(minutes=2), device_id=people.lo, facility=10,
                       severity="warning", message="sshd[1]: Failed password for 100%_root",
                       app_name="sshd", msgid=None),
                Syslog(timestamp=NOW - timedelta(minutes=3), device_id=people.win, facility=1,
                       severity="info", message="Service started", app_name="EventLog"),
            ])
            await db.commit()
    run(go())


def api(run, user, method, path, body=None):
    app = FastAPI()
    app.include_router(syslog_routes.router)
    from app import audit

    async def dep():
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = dep

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://t") as c:
            r = await c.request(method, path, json=body)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


def test_syslog_filters_by_facility_app_msgid_and_os(run, people):
    _seed_syslogs(run, people)
    op = people.op

    def msgs(qs):
        code, rows = api(run, op, "GET", "/syslogs?" + qs)
        assert code == 200, rows
        return [r["message"][:10] for r in rows]
    assert len(msgs("")) == 3
    assert msgs("facility=23") == ["%LINK-3-UP"]
    assert msgs("facility=10&facility=1") == ["sshd[1]: F", "Service st"]
    assert msgs("app_name=SSHD") == ["sshd[1]: F"]
    assert msgs("msgid=link-3-updown") == ["%LINK-3-UP"]
    assert msgs("os_type=windows") == ["Service st"]
    assert msgs("os_type=linux,cisco_ios") == ["%LINK-3-UP", "sshd[1]: F"]
    assert msgs("severity=error&severity=warning") == ["%LINK-3-UP", "sshd[1]: F"]
    assert msgs("keyword=100%25_") == ["sshd[1]: F"]        # % and _ are literal
    assert msgs("keyword=%25") == ["%LINK-3-UP", "sshd[1]: F"]   # both contain a %
    assert msgs("keyword=_") == ["sshd[1]: F"]
    code, rows = api(run, op, "GET", "/syslogs?facility=23")
    assert (rows[0]["facility_name"], rows[0]["os_type"], rows[0]["hostname"]) == (
        "local7", "cisco_ios", "sw")
    code, f = api(run, op, "GET", "/syslogs/facets")
    assert {x["value"] for x in f["os_types"]} == {"cisco_ios", "linux", "windows"}
    assert {x["value"] for x in f["app_names"]} == {"LINK", "sshd", "EventLog"}
    assert api(run, people.aud, "GET", "/syslogs")[0] == 403


def test_saved_filters_private_shared_and_audited(run, people):
    op, admin = people.op, people.admin
    body = {"name": "core flaps", "filters": {"msgid": "LINK-3-UPDOWN", "facility": [23],
                                              "os_type": ["cisco_ios"], "hours": 6}}
    code, f = api(run, op, "POST", "/syslogs/filters", body)
    assert code == 201 and f["mine"] and f["filters"]["facility"] == [23]
    assert api(run, op, "POST", "/syslogs/filters", body)[0] == 409
    assert api(run, admin, "GET", "/syslogs/filters")[1] == []          # private
    code, f = api(run, op, "PUT", f"/syslogs/filters/{f['id']}", {**body, "shared": True})
    [seen] = api(run, admin, "GET", "/syslogs/filters")[1]
    assert seen["owner"] == "d-op" and not seen["mine"]
    assert api(run, op, "POST", "/syslogs/filters",
               {"name": "x", "filters": {"hours": 0}})[0] == 422
    assert api(run, admin, "DELETE", f"/syslogs/filters/{f['id']}")[0] == 204
    acts = [a for a, _, _ in audit_actions(run, "syslog_filter.")]
    assert acts == ["syslog_filter.create", "syslog_filter.update", "syslog_filter.delete"]

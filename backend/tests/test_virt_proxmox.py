"""Proxmox VE connector and the login back-off shared by every platform.

Proxmox is exercised against an in-process fake of its REST API over plain
HTTP (the same approach as the vSphere and Prism fakes in test_virt.py).
"""
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app import audit
from app.api.deps import get_current_user
from app.api.routes import virt as virt_routes
from app.core.database import AsyncSessionLocal
from app.core.security import encrypt_value, hash_password
from app.models.credential import Credential
from app.models.device import Device
from app.models.user import User
from app.models.virt import Cluster, HypervisorHost, VirtConnection, VirtualMachine
from app.virt import base, kvm, load_connectors, nutanix, proxmox, service, vmware, xen
from app.virt.base import AuthError, ConnectorError, Endpoint

SECRET = "0b1f2c3d-pve-secret-77"
TOKEN = "nms@pve!monitor"


class FakePve(BaseHTTPRequestHandler):
    clustered = True
    forbid_resources = False
    calls: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, data):
        body = json.dumps({"data": data} if code == 200 else {"errors": "x"}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        FakePve.calls.append(self.path)
        if self.headers.get("Authorization") != f"PVEAPIToken={TOKEN}={SECRET}":
            return self._send(401, None)
        p = self.path.removeprefix("/api2/json")
        if p == "/version":
            return self._send(200, {"version": "8.2.4", "release": "8.2"})
        if p == "/cluster/status":
            nodes = [{"type": "node", "name": "pve1", "ip": "10.81.0.11", "online": 1}]
            if self.clustered:
                nodes.append({"type": "node", "name": "pve2", "ip": "10.81.0.12", "online": 0})
                return self._send(200, [{"type": "cluster", "name": "lab-cl", "quorate": 1, "nodes": 2}] + nodes)
            return self._send(200, nodes)
        if p == "/cluster/resources":
            if self.forbid_resources:
                return self._send(403, None)
            res = [
                {"type": "node", "node": "pve1", "status": "online", "cpu": 0.25, "maxcpu": 16,
                 "mem": 32 * 2**30, "maxmem": 64 * 2**30, "uptime": 1000},
                {"type": "qemu", "vmid": 100, "name": "web01", "node": "pve1", "status": "running",
                 "cpu": 0.5, "maxcpu": 4, "mem": 2 * 2**30, "maxmem": 8 * 2**30, "maxdisk": 32 * 2**30},
                {"type": "qemu", "vmid": 101, "name": "noagent", "node": "pve1", "status": "running",
                 "cpu": 0.1, "maxcpu": 2, "mem": 2**30, "maxmem": 4 * 2**30},
                {"type": "qemu", "vmid": 102, "name": "stopped", "node": "pve1", "status": "stopped",
                 "maxcpu": 2, "maxmem": 2**30},
                {"type": "qemu", "vmid": 9000, "name": "tmpl", "node": "pve1", "status": "stopped",
                 "template": 1},
                {"type": "lxc", "vmid": 200, "name": "dns01", "node": "pve1", "status": "running",
                 "cpu": 0.02, "maxcpu": 1, "mem": 2**28, "maxmem": 2**30},
                {"type": "storage", "storage": "local", "node": "pve1"},
            ]
            if self.clustered:
                res.insert(1, {"type": "node", "node": "pve2", "status": "offline", "maxcpu": 8,
                               "maxmem": 32 * 2**30})
            return self._send(200, res)
        if p.endswith("/config"):
            return self._send(200, {"ostype": "ubuntu" if "/lxc/" in p else "l26"})
        if p == "/nodes/pve1/qemu/100/agent/network-get-interfaces":
            return self._send(200, {"result": [
                {"name": "lo", "ip-addresses": [{"ip-address": "127.0.0.1"}, {"ip-address": "::1"}]},
                {"name": "eth0", "ip-addresses": [{"ip-address": "10.81.0.21"},
                                                  {"ip-address": "fe80::1"}]}]})
        if p == "/nodes/pve1/qemu/101/agent/network-get-interfaces":
            return self._send(500, None)                 # "QEMU guest agent is not running"
        if p == "/nodes/pve1/lxc/200/interfaces":
            return self._send(200, [{"name": "lo", "inet": "127.0.0.1/8"},
                                    {"name": "eth0", "inet": "10.81.0.31/24", "inet6": "fe80::2/64"}])
        return self._send(404, None)


class Refuse(BaseHTTPRequestHandler):
    """Answers every request with 401, for the other platforms' logins."""
    def log_message(self, *a):
        pass

    def _no(self):
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST = _no


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture(autouse=True)
def plain_http(monkeypatch):
    monkeypatch.setattr(base, "SCHEME", "http")
    FakePve.clustered, FakePve.forbid_resources, FakePve.calls = True, False, []


@pytest.fixture
def pve():
    srv = serve(FakePve)
    yield srv
    srv.shutdown()


def ep(port, user=TOKEN):
    return Endpoint(address="127.0.0.1", port=port, username=user, verify_tls=False)


def call(run, user, method, path, body=None):
    app = FastAPI()
    app.include_router(virt_routes.router)

    async def as_user():
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = as_user

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.request(method, path, json=body)
            return r.status_code, (r.json() if r.content else None), r.text
    st, js, raw = run(go())
    assert SECRET not in raw
    return st, js


@pytest.fixture
def people(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="px-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="px-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            web = Device(ip_address="10.81.0.21", hostname="web01", status="up")
            node = Device(ip_address="10.81.0.11", hostname="pve1", status="up")
            token = Credential(name="pve-token", type="proxmox", username=TOKEN,
                               password=encrypt_value(SECRET))
            vc = Credential(name="vc", type="vcenter", username="admin", password=encrypt_value(SECRET))
            db.add_all([admin, op, web, node, token, vc])
            await db.commit()
            for o in (admin, op):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, web=web.id, node=node.id,
                                   token=token.id, vc=vc.id)
    return run(go())


def rows(run, model, **where):
    async def go():
        async with AsyncSessionLocal() as db:
            q = select(model)
            for k, v in where.items():
                q = q.where(getattr(model, k) == v)
            return (await db.execute(q)).scalars().all()
    return run(go())


def set_secret(run, cred_id, secret):
    async def go():
        async with AsyncSessionLocal() as db:
            (await db.get(Credential, cred_id)).password = encrypt_value(secret)
            await db.commit()
    run(go())


def make_due(run, name):
    async def go():
        async with AsyncSessionLocal() as db:
            c = (await db.execute(select(VirtConnection).where(VirtConnection.name == name))).scalar_one()
            c.last_poll_at = None
            await db.commit()
    run(go())


# ── connector ───────────────────────────────────────────────────────────────

def test_proxmox_reads_cluster_vms_and_containers(run, pve):
    assert load_connectors()["proxmox"].credential_type == "proxmox"
    inv = run(proxmox.ProxmoxConnector().collect(ep(pve.server_port), SECRET))
    assert [(c.external_id, c.detail["quorate"]) for c in inv.clusters] == [("lab-cl", True)]

    hosts = {h.name: h for h in inv.hosts}
    assert hosts["pve1"].state == "connected" and hosts["pve1"].address == "10.81.0.11"
    assert hosts["pve1"].cpu_pct == 25.0 and hosts["pve1"].memory_pct == 50.0
    assert hosts["pve1"].cpu_cores == 16 and hosts["pve1"].version == "Proxmox VE 8.2.4"
    assert hosts["pve2"].state == "disconnected" and hosts["pve2"].cpu_pct is None
    assert {h.cluster_external_id for h in inv.hosts} == {"lab-cl"}

    vms = {v.name: v for v in inv.vms}
    assert set(vms) == {"web01", "noagent", "stopped", "dns01"}        # template and storage skipped
    web = vms["web01"]
    assert web.external_id == "qemu/100" and web.host_external_id == "pve1"
    assert web.power_state == "on" and web.cpu_pct == 50.0 and web.memory_pct == 25.0
    assert web.ip_addresses == ["10.81.0.21"]                          # no loopback / link-local
    assert web.guest_os == "Linux" and web.disk_bytes == 32 * 2**30
    assert web.detail["kind"] == "vm" and web.detail["pve_type"] == "qemu"
    assert web.detail["vmid"] == 100 and web.detail["ip_source"] == "guest agent"
    # No guest agent: listed, just without addresses.
    assert vms["noagent"].ip_addresses == [] and vms["noagent"].detail["ip_source"] == "unavailable"
    # Stopped guests are not asked for addresses and report no usage.
    assert vms["stopped"].power_state == "off" and vms["stopped"].cpu_pct is None
    assert not any("/102/agent" in c for c in FakePve.calls)
    ct = vms["dns01"]
    assert ct.external_id == "lxc/200" and ct.detail["kind"] == "container"
    assert ct.ip_addresses == ["10.81.0.31"] and ct.guest_os == "Ubuntu"
    assert inv.counts() == {"clusters": 1, "hosts": 2, "vms": 4, "vms_on": 3}


def test_proxmox_standalone_node_and_failures(run, pve):
    FakePve.clustered = False
    inv = run(proxmox.ProxmoxConnector().collect(ep(pve.server_port), SECRET))
    assert inv.clusters == [] and [h.cluster_external_id for h in inv.hosts] == [None]

    c = proxmox.ProxmoxConnector()
    with pytest.raises(AuthError) as e:
        run(c.collect(ep(pve.server_port), "wrong-secret"))
    assert str(e.value) == "Proxmox refused the API token"

    FakePve.calls = []
    for user in ("root@pam", "monitor", "a@b!c d"):
        with pytest.raises(ConnectorError) as e:
            run(c.collect(ep(pve.server_port, user), SECRET))
        assert "token ID" in str(e.value) and not isinstance(e.value, AuthError)
    assert FakePve.calls == []                                         # nothing sent
    with pytest.raises(ConnectorError):
        run(c.collect(ep(pve.server_port), "bad\r\nX-Injected: 1"))

    FakePve.forbid_resources = True
    with pytest.raises(ConnectorError) as e:
        run(c.collect(ep(pve.server_port), SECRET))
    assert "PVEAuditor" in str(e.value) and not isinstance(e.value, AuthError)

    with pytest.raises(ConnectorError) as e:
        run(c.collect(ep(1), SECRET))
    assert str(e.value).startswith("Cannot read Proxmox") and SECRET not in str(e.value)


def test_every_platform_reports_a_refused_login_as_auth_error(run, monkeypatch):
    srv = serve(Refuse)
    try:
        for conn in (vmware.VmwareConnector(), nutanix.NutanixConnector()):
            with pytest.raises(AuthError):
                run(conn.collect(Endpoint("127.0.0.1", srv.server_port, "admin", False), SECRET))
    finally:
        srv.shutdown()
    with pytest.raises(AuthError):
        xen._value({"Status": "Failure", "ErrorDescription": ["SESSION_AUTHENTICATION_FAILED"]})

    class AuthenticationException(Exception):
        pass

    def refuse(*a, **k):
        raise AuthenticationException("no")
    monkeypatch.setattr(kvm, "run_commands", refuse)
    with pytest.raises(AuthError):
        run(kvm.KvmConnector().collect(Endpoint("10.0.0.1", None, "u", True), SECRET))


# ── service, API and back-off ───────────────────────────────────────────────

def test_proxmox_connection_poll_and_tree(run, people, pve):
    body = {"name": "pve-lab", "platform": "proxmox", "address": "127.0.0.1",
            "port": pve.server_port, "credential_id": people.token, "verify_tls": False}
    assert call(run, people.admin, "POST", "/virt/connections", body | {"credential_id": people.vc})[0] == 422
    st, conn = call(run, people.admin, "POST", "/virt/connections", body)
    assert st == 201 and conn["platform"] == "proxmox" and conn["polling_paused"] is False

    st, res = call(run, people.op, "POST", f"/virt/connections/{conn['id']}/poll")
    assert st == 200 and res["ok"] is True
    assert res["vms"] == 4 and res["hosts_linked"] == 1 and res["vms_linked"] == 1

    (cl,) = rows(run, Cluster)
    assert cl.name == "lab-cl" and cl.rollup["hosts"] == 2 and cl.rollup["hosts_connected"] == 1
    web, = rows(run, VirtualMachine, name="web01")
    assert web.device_id == people.web and web.detail["kind"] == "vm"
    node, = rows(run, HypervisorHost, name="pve1")
    assert node.device_id == people.node

    st, tree = call(run, people.op, "GET", "/virt/tree")
    assert st == 200
    text = json.dumps(tree)
    assert '"kind": "container"' in text and '"kind": "vm"' in text


def test_three_refused_logins_pause_polling_until_test_or_edit(run, people, pve):
    async def add():
        async with AsyncSessionLocal() as db:
            db.add(VirtConnection(name="pve-b", platform="proxmox", address="127.0.0.1",
                                  port=pve.server_port, credential_id=people.token, verify_tls=False))
            await db.commit()
    run(add())
    set_secret(run, people.token, "expired-secret")

    for n in (1, 2, 3):
        make_due(run, "pve-b")
        assert run(service.run_due()) == {"polled": 1, "ok": 0, "failed": 1}
        c, = rows(run, VirtConnection, name="pve-b")
        assert c.counts["auth_failures"] == n and c.last_error == "Proxmox refused the API token"
    # Paused: due again, but the worker leaves it alone and the account is not hammered.
    make_due(run, "pve-b")
    FakePve.calls = []
    assert run(service.run_due())["polled"] == 0 and FakePve.calls == []
    st, listed = call(run, people.op, "GET", "/virt/connections")
    assert listed[0]["polling_paused"] is True and listed[0]["auth_failures"] == 3

    # A failing test does not lift the pause; a working one does.
    st, res = call(run, people.admin, "POST", f"/virt/connections/{listed[0]['id']}/test")
    assert res["ok"] is False
    assert rows(run, VirtConnection, name="pve-b")[0].counts["auth_failures"] == 3
    set_secret(run, people.token, SECRET)
    st, res = call(run, people.admin, "POST", f"/virt/connections/{listed[0]['id']}/test")
    assert res["ok"] is True
    c, = rows(run, VirtConnection, name="pve-b")
    assert "auth_failures" not in c.counts
    assert run(service.run_due())["ok"] == 1                          # polling resumed

    # Editing also resumes; an unreachable host is not a refused login.
    set_secret(run, people.token, "expired-again")
    for _ in range(3):
        make_due(run, "pve-b")
        run(service.run_due())
    assert service.polling_paused(rows(run, VirtConnection, name="pve-b")[0])
    edit = {"name": "pve-b", "platform": "proxmox", "address": "127.0.0.1", "port": 1,
            "credential_id": people.token, "verify_tls": False}
    st, out = call(run, people.admin, "PUT", f"/virt/connections/{listed[0]['id']}", edit)
    assert st == 200 and out["polling_paused"] is False
    make_due(run, "pve-b")
    run(service.run_due())
    c, = rows(run, VirtConnection, name="pve-b")
    assert c.last_error.startswith("Cannot read Proxmox") and "auth_failures" not in c.counts

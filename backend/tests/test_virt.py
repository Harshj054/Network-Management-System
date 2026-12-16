"""Task 8.3: hypervisor connectors, the virtual inventory tree and its API.

Every platform is exercised against an in-process fake: vSphere REST (both
the /api and legacy /rest flavours) and Prism over plain HTTP, XAPI over
XML-RPC, and KVM with the SSH call replaced by canned `virsh` output.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from xmlrpc.server import SimpleXMLRPCServer

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app import audit
from app.api.deps import get_current_user
from app.api.routes import virt as virt_routes
from app.core.database import AsyncSessionLocal
from app.core.security import encrypt_value, hash_password
from app.models.audit_event import AuditEvent
from app.models.credential import Credential
from app.models.device import Device
from app.models.metric import Metric
from app.models.user import User
from app.models.virt import Cluster, HypervisorHost, VirtConnection, VirtualMachine
from app.virt import base, kvm, load_connectors, service
from app.virt.base import ConnectorError, Endpoint

SECRET = "s3cret-Virt-9"
ROUTERS = [virt_routes.router, virt_routes.device_router]


# ── fakes ───────────────────────────────────────────────────────────────────

def serve(handler_cls):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _basic(headers) -> str:
    import base64
    raw = headers.get("Authorization", "Basic Og==").split()[-1]
    return base64.b64decode(raw).decode()


class Vsphere(BaseHTTPRequestHandler):
    legacy = False
    vms_present = ("vm-1", "vm-2")
    deleted: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        want = "/rest/com/vmware/cis/session" if self.legacy else "/api/session"
        if self.path != want:
            return self._send(404, {})
        if _basic(self.headers) != f"admin:{SECRET}":
            return self._send(401, {"error": "bad"})
        self._send(201, {"value": "tok"} if self.legacy else "tok")

    def do_DELETE(self):
        Vsphere.deleted.append(self.path)
        self._send(200, {})

    def do_GET(self):
        if self.headers.get("vmware-api-session-id") != "tok":
            return self._send(401, {})
        pre = "/rest" if self.legacy else "/api"
        if not self.path.startswith(pre):
            return self._send(404, {})
        p = self.path[len(pre):]
        wrap = (lambda x: {"value": x}) if self.legacy else (lambda x: x)
        hosts = [{"host": "host-1", "name": "10.80.0.11", "connection_state": "CONNECTED",
                  "power_state": "POWERED_ON"},
                 {"host": "host-2", "name": "esx2.lab", "connection_state": "DISCONNECTED",
                  "power_state": "POWERED_ON"}]
        vms = [v for v in (
            {"vm": "vm-1", "name": "web01", "power_state": "POWERED_ON", "cpu_count": 2,
             "memory_size_MiB": 4096},
            {"vm": "vm-2", "name": "db01", "power_state": "POWERED_OFF", "cpu_count": 4,
             "memory_size_MiB": 8192}) if v["vm"] in self.vms_present]
        if p == "/vcenter/cluster":
            return self._send(200, wrap([{"cluster": "domain-c1", "name": "Prod-Cluster",
                                          "ha_enabled": True}]))
        if p.startswith("/vcenter/host"):
            return self._send(200, wrap(hosts))
        if p.startswith("/vcenter/vm?"):
            hid = p.split("=")[-1]
            return self._send(200, wrap([v for v in vms if (v["vm"] == "vm-1") == (hid == "host-1")]))
        if p == "/vcenter/vm":
            return self._send(200, wrap(vms))
        if p == "/vcenter/datastore":
            return self._send(200, wrap([{"datastore": "ds1", "capacity": 1000, "free_space": 400}]))
        if p == "/vcenter/vm/vm-1/guest/identity":
            return self._send(200, wrap({"ip_address": "10.80.0.21",
                                         "full_name": {"default_message": "Ubuntu Linux (64-bit)"}}))
        return self._send(404, {})


class Prism(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if _basic(self.headers) != f"admin:{SECRET}":
            self.send_response(401)
            self.end_headers()
            return
        p = self.path[len("/PrismGateway/services/rest/v2.0"):]
        if p == "/clusters":
            data = [{"uuid": "c-1", "name": "NTNX-1", "version": "6.5", "num_nodes": 1}]
        elif p == "/hosts":
            data = [{"uuid": "h-1", "name": "node-a", "cluster_uuid": "c-1",
                     "hypervisor_address": "10.81.0.1", "state": "NORMAL", "num_cpu_cores": 32,
                     "cpu_frequency_in_hz": 2400000000, "memory_capacity_in_bytes": 512 * 2**30,
                     "stats": {"hypervisor_cpu_usage_ppm": "254000",
                               "hypervisor_memory_usage_ppm": "612345"}}]
        elif p.startswith("/vms"):
            data = [{"uuid": "v-1", "name": "app1", "power_state": "on", "num_vcpus": 2,
                     "num_cores_per_vcpu": 2, "memory_mb": 2048, "host_uuid": "h-1",
                     "vm_nics": [{"ip_address": "10.81.0.50"}],
                     "vm_disk_info": [{"size": 100, "is_cdrom": False}, {"size": 5, "is_cdrom": True}]},
                    {"uuid": "v-2", "name": "app2", "power_state": "off", "num_vcpus": 1,
                     "memory_mb": 1024}]
        else:
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps({"entities": data}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def xapi_server():
    srv = SimpleXMLRPCServer(("127.0.0.1", 0), logRequests=False, allow_none=True)
    srv.logged_out = False

    def ok(v):
        return {"Status": "Success", "Value": v}

    class Session:
        def login_with_password(self, u, p, v, o):
            if p != SECRET:
                return {"Status": "Failure", "ErrorDescription": ["SESSION_AUTHENTICATION_FAILED"]}
            return ok("OpaqueRef:sess")

        def logout(self, s):
            srv.logged_out = True
            return ok("")
    recs = {
        "pool": {"OpaqueRef:p": {"uuid": "pool-1", "name_label": "", "master": "OpaqueRef:h1"}},
        "host": {"OpaqueRef:h1": {"uuid": "xh-1", "name_label": "xen1", "address": "10.82.0.1",
                                  "enabled": True, "metrics": "OpaqueRef:hm1",
                                  "software_version": {"product_brand": "XCP-ng",
                                                       "product_version": "8.2.1"},
                                  "cpu_info": {"cpu_count": "4", "speed": "2400.000"}}},
        "host_metrics": {"OpaqueRef:hm1": {"memory_total": str(64 * 2**30),
                                           "memory_free": str(16 * 2**30), "live": True}},
        "host_cpu": {f"OpaqueRef:c{i}": {"host": "OpaqueRef:h1", "utilisation": u}
                     for i, u in enumerate([0.1, 0.3, 0.2, 0.4])},
        "VM": {"OpaqueRef:v1": {"uuid": "xv-1", "name_label": "mail", "power_state": "Running",
                                "resident_on": "OpaqueRef:h1", "metrics": "OpaqueRef:vm1",
                                "guest_metrics": "OpaqueRef:g1", "is_a_template": False,
                                "is_a_snapshot": False, "is_control_domain": False},
               "OpaqueRef:d0": {"uuid": "d0", "name_label": "dom0", "is_control_domain": True,
                                "is_a_template": False, "is_a_snapshot": False},
               "OpaqueRef:t": {"uuid": "t", "name_label": "tmpl", "is_a_template": True,
                               "is_a_snapshot": False, "is_control_domain": False}},
        "VM_metrics": {"OpaqueRef:vm1": {"VCPUs_number": "2", "memory_actual": str(2**31)}},
        "VM_guest_metrics": {"OpaqueRef:g1": {"networks": {"0/ip": "10.82.0.20"},
                                              "os_version": {"name": "Debian 12"}}},
    }

    class Root:
        pass
    root = Root()
    root.session = Session()
    for cls, data in recs.items():
        setattr(root, cls, type(cls, (), {"get_all_records": staticmethod(lambda s, d=data: ok(d))})())
    srv.register_instance(root, allow_dotted_names=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


KVM_OUT = {
    "hostname": "kvm01\n",
    "nodeinfo": "CPU(s):              8\nCPU frequency:       2400 MHz\nMemory size:         16384000 KiB\n",
    "nodememstats": ("total  :             16384000 KiB\nfree   :              4096000 KiB\n"
                     "buffers:               100000 KiB\ncached :              1000000 KiB\n"),
    "nodecpustats": "usage:            12.5%\nidle:             87.5%\n",
    "version": "Running hypervisor: QEMU 6.2.0\n",
    "domstats": ("Domain: 'vm-a'\n  state.state=1\n  cpu.time=1000000000\n  balloon.current=2097152\n"
                 "  balloon.available=2000000\n  balloon.unused=500000\n  vcpu.current=2\n"
                 "  block.count=1\n  block.0.capacity=10737418240\n\n"
                 "Domain: 'vm-b'\n  state.state=5\n  balloon.maximum=1048576\n  vcpu.maximum=1\n"),
    "domifaddr": "Domain: vm-a\n vnet0      52:54:00:aa:bb:cc    ipv4         10.83.0.10/24\n",
}


@pytest.fixture(autouse=True)
def plain_http(monkeypatch):
    monkeypatch.setattr(base, "SCHEME", "http")
    Vsphere.legacy = False
    Vsphere.vms_present = ("vm-1", "vm-2")


@pytest.fixture
def vsphere():
    srv = serve(Vsphere)
    yield srv
    srv.shutdown()


# ── helpers ─────────────────────────────────────────────────────────────────

def call(run, user, method, path, body=None, params=None):
    app = FastAPI()
    for r in ROUTERS:
        app.include_router(r)

    async def as_user():
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = as_user

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = await c.request(method, path, json=body, params=params)
            return r.status_code, (r.json() if r.content else None), r.text
    st, js, raw = run(go())
    assert SECRET not in raw
    return st, js


@pytest.fixture
def people(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="v-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="v-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            lim = User(username="v-lim", role="operator", is_active=True, device_scope="groups",
                       hashed_password=hash_password("Lim-pass-123"))
            host_dev = Device(ip_address="10.80.0.11", hostname="esx1", status="up")
            vm_dev = Device(ip_address="10.80.0.21", hostname="web01", status="up")
            other = Device(ip_address="10.80.0.99", hostname="other", status="up")
            creds = {t: Credential(name=f"cred-{t}", type=t, username="admin",
                                   password=encrypt_value(SECRET))
                     for t in ("vcenter", "prism", "xapi", "ssh", "snmp_v2c")}
            db.add_all([admin, op, lim, host_dev, vm_dev, other, *creds.values()])
            await db.commit()
            for o in (admin, op, lim):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, lim=lim, host_dev=host_dev.id,
                                   vm_dev=vm_dev.id, other=other.id,
                                   cred={t: c.id for t, c in creds.items()})
    return run(go())


def actions(run, prefix):
    async def go():
        async with AsyncSessionLocal() as db:
            return [e.action for e in (await db.execute(select(AuditEvent).where(
                AuditEvent.action.startswith(prefix, autoescape=True))
                .order_by(AuditEvent.seq))).scalars()]
    return run(go())


def rows(run, model, **where):
    async def go():
        async with AsyncSessionLocal() as db:
            q = select(model)
            for k, v in where.items():
                q = q.where(getattr(model, k) == v)
            return (await db.execute(q)).scalars().all()
    return run(go())


# ── connectors ──────────────────────────────────────────────────────────────

def test_each_connector_reads_its_platform(run, vsphere):
    R = load_connectors()
    assert set(R) == {"vmware", "nutanix", "xen", "kvm", "proxmox", "hyperv"}
    for legacy in (False, True):
        Vsphere.legacy = legacy
        inv = run(R["vmware"].collect(Endpoint("127.0.0.1", vsphere.server_port, "admin", False), SECRET))
        assert inv.counts() == {"clusters": 1, "hosts": 2, "vms": 2, "vms_on": 1}
        h1, h2 = inv.hosts
        assert (h1.cluster_external_id, h1.state, h1.address) == ("domain-c1", "connected", "10.80.0.11")
        assert h2.state == "disconnected" and h2.address is None
        web = inv.vms[0]
        assert (web.host_external_id, web.ip_addresses, web.memory_bytes, web.cpu_pct) == \
            ("host-1", ["10.80.0.21"], 4 * 2**30, None)
        assert inv.clusters[0].detail["datastore_free_bytes"] == 400
        assert Vsphere.deleted[-1] == ("/rest/com/vmware/cis/session" if legacy else "/api/session")
        with pytest.raises(ConnectorError, match="refused"):
            run(R["vmware"].collect(Endpoint("127.0.0.1", vsphere.server_port, "admin", False), "nope"))

    prism = serve(Prism)
    try:
        inv = run(R["nutanix"].collect(Endpoint("127.0.0.1", prism.server_port, "admin", False), SECRET))
    finally:
        prism.shutdown()
    h, = inv.hosts
    assert (h.cpu_pct, h.memory_pct, h.cpu_mhz, h.cluster_external_id) == (25.4, 61.23, 2400.0, "c-1")
    assert [(v.vcpus, v.ip_addresses, v.disk_bytes, v.power_state) for v in inv.vms] == \
        [(4, ["10.81.0.50"], 100, "on"), (1, [], None, "off")]

    x = xapi_server()
    try:
        inv = run(R["xen"].collect(Endpoint("127.0.0.1", x.server_address[1], "root", False), SECRET))
        with pytest.raises(ConnectorError, match="refused"):
            run(R["xen"].collect(Endpoint("127.0.0.1", x.server_address[1], "root", False), "bad"))
    finally:
        x.shutdown()
    assert x.logged_out and [c.name for c in inv.clusters] == ["xen1"]
    assert (inv.hosts[0].cpu_pct, inv.hosts[0].memory_pct, inv.hosts[0].version) == (25.0, 75.0, "XCP-ng 8.2.1")
    assert [(v.name, v.ip_addresses, v.guest_os) for v in inv.vms] == [("mail", ["10.82.0.20"], "Debian 12")]


def test_kvm_parses_virsh_and_computes_cpu_from_two_samples(run, monkeypatch):
    kvm._cpu_samples.clear()
    monkeypatch.setattr(kvm, "run_commands", lambda *a, **k: KVM_OUT)
    inv = run(kvm.KvmConnector().collect(Endpoint("10.83.0.1", None, "u", True), "pw"))
    h, = inv.hosts
    assert (h.name, h.cpu_pct, h.memory_pct, h.version, h.cpu_cores) == ("kvm01", 12.5, 68.29, "QEMU 6.2.0", 8)
    a, b = inv.vms
    assert (a.power_state, a.ip_addresses, a.memory_pct, a.disk_bytes, a.cpu_pct) == \
        ("on", ["10.83.0.10"], 75.0, 10737418240, None)
    assert b.power_state == "off"
    later = dict(KVM_OUT, domstats=KVM_OUT["domstats"].replace("cpu.time=1000000000", "cpu.time=3000000000"))
    t0 = kvm._cpu_samples[("10.83.0.1", "vm-a")][1]
    assert kvm.parse("10.83.0.1", later, now=t0 + 10).vms[0].cpu_pct == 10.0   # 2 s over 10 s × 2 vCPU

    def refuse(*a, **k):
        raise type("AuthenticationException", (Exception,), {})("bad password " + SECRET)
    monkeypatch.setattr(kvm, "run_commands", refuse)
    with pytest.raises(ConnectorError) as e:
        run(kvm.KvmConnector().collect(Endpoint("10.83.0.1", None, "u", True), SECRET))
    assert SECRET not in str(e.value)


def test_rollup_maths():
    N = SimpleNamespace
    hosts = [N(cpu_cores=8, memory_bytes=100, cpu_pct=20, memory_pct=50, state="connected"),
             N(cpu_cores=8, memory_bytes=100, cpu_pct=40, memory_pct=None, state="disconnected")]
    vms = [N(power_state="on", vcpus=4, memory_bytes=50), N(power_state="on", vcpus=4, memory_bytes=100),
           N(power_state="off", vcpus=16, memory_bytes=999)]
    r = service.rollup(hosts, vms)
    assert (r["hosts"], r["hosts_connected"], r["vms_on"], r["vms_off"]) == (2, 1, 2, 1)
    assert (r["cpu_pct_avg"], r["cpu_pct_max"], r["memory_pct_avg"]) == (30.0, 40, 50.0)
    assert (r["vcpus_allocated"], r["vcpu_per_core"], r["memory_overcommit"]) == (8, 0.5, 0.75)


# ── service and API ─────────────────────────────────────────────────────────

def test_poll_saves_tree_links_devices_and_drops_vanished_vms(run, people, vsphere):
    st, c = call(run, people.admin, "POST", "/virt/connections", {
        "name": "vCenter", "platform": "vmware", "address": "127.0.0.1",
        "port": vsphere.server_port, "credential_id": people.cred["vcenter"], "verify_tls": False})
    assert st == 201
    st, res = call(run, people.op, "POST", f"/virt/connections/{c['id']}/poll")
    assert st == 200 and res["ok"] and res["hosts_linked"] == 1 and res["vms_linked"] == 1

    host, = rows(run, HypervisorHost, external_id="host-1")
    assert host.device_id == people.host_dev
    web, = rows(run, VirtualMachine, external_id="vm-1")
    assert web.device_id == people.vm_dev and web.host_id == host.id
    cl, = rows(run, Cluster)
    assert cl.rollup["hosts"] == 2 and cl.rollup["vms_on"] == 1 and cl.rollup["hosts_connected"] == 1
    assert cl.rollup["detail"]["datastore_capacity_bytes"] == 1000
    m = rows(run, Metric, device_id=people.host_dev)
    assert [(x.metric_name, x.metric_value) for x in m] == [("hv_vms_running", 1.0)]

    Vsphere.vms_present = ("vm-1",)
    st, res = call(run, people.admin, "POST", f"/virt/connections/{c['id']}/poll")
    assert res["vms"] == 1 and [v.external_id for v in rows(run, VirtualMachine)] == ["vm-1"]

    st, tree = call(run, people.op, "GET", "/virt/tree")
    conn, = tree
    hosts = conn["clusters"][0]["hosts"]
    assert [h["name"] for h in hosts] == ["10.80.0.11", "esx2.lab"]
    assert [v["name"] for v in hosts[0]["vms"]] == ["web01"]
    st, filtered = call(run, people.op, "GET", "/virt/tree", params={"q": "10.80.0.21"})
    assert [v["name"] for v in filtered[0]["clusters"][0]["hosts"][0]["vms"]] == ["web01"]
    st, summary = call(run, people.op, "GET", "/virt/summary")
    assert summary["by_platform"]["vmware"] == {"connections": 1, "clusters": 1, "hosts": 2,
                                                "vms": 1, "vms_on": 1}

    st, as_host = call(run, people.op, "GET", f"/devices/{people.host_dev}/virtual")
    assert as_host["role"] == "host" and [v["name"] for v in as_host["vms"]] == ["web01"]
    st, as_vm = call(run, people.op, "GET", f"/devices/{people.vm_dev}/virtual")
    assert as_vm["role"] == "vm" and as_vm["host"]["external_id"] == "host-1"
    assert as_vm["cluster"]["name"] == "Prod-Cluster"
    assert call(run, people.op, "GET", f"/devices/{people.other}/virtual")[1] == {"role": None}

    # A restricted account sees nothing it has no grant for, and cannot poll.
    st, tree = call(run, people.lim, "GET", "/virt/tree")
    assert tree == []
    assert call(run, people.lim, "POST", f"/virt/connections/{c['id']}/poll")[0] == 403
    assert actions(run, "virt.") == ["virt.connection.poll", "virt.connection.poll"]
    assert actions(run, "virt_connection") == ["virt_connection.create"]


def test_validation_permissions_and_failures_never_leak_the_secret(run, people, vsphere):
    body = {"name": "vc", "platform": "vmware", "address": "127.0.0.1", "port": vsphere.server_port,
            "credential_id": people.cred["vcenter"], "verify_tls": False}
    assert call(run, people.op, "POST", "/virt/connections", body)[0] == 403
    assert call(run, people.admin, "POST", "/virt/connections",
                body | {"credential_id": people.cred["prism"]})[0] == 422
    assert call(run, people.admin, "POST", "/virt/connections",
                body | {"address": "https://vc.lab/sdk"})[0] == 422
    assert call(run, people.admin, "POST", "/virt/connections", body | {"interval_seconds": 5})[0] == 422
    st, c = call(run, people.admin, "POST", "/virt/connections", body)
    assert st == 201 and "password" not in c
    assert call(run, people.admin, "POST", "/virt/connections", body | {"name": "VC"})[0] == 409
    assert call(run, people.admin, "PUT", f"/virt/connections/{c['id']}",
                body | {"platform": "nutanix", "credential_id": people.cred["prism"]})[0] == 422

    st, res = call(run, people.admin, "POST", f"/virt/connections/{c['id']}/test")
    assert res == {"ok": True, "clusters": 1, "hosts": 2, "vms": 2, "vms_on": 1}
    assert rows(run, HypervisorHost) == []                      # test stores nothing
    assert call(run, people.op, "POST", f"/virt/connections/{c['id']}/test")[0] == 403

    async def wrong_password():
        async with AsyncSessionLocal() as db:
            cred = await db.get(Credential, people.cred["vcenter"])
            cred.password = encrypt_value("not-" + SECRET)
            await db.commit()
    run(wrong_password())
    st, res = call(run, people.admin, "POST", f"/virt/connections/{c['id']}/poll")
    assert res == {"ok": False, "error": "vCenter refused the user name or password"}
    st, listed = call(run, people.op, "GET", "/virt/connections")
    assert listed[0]["last_ok"] is False and listed[0]["credential_name"] == "cred-vcenter"

    # The worker path: due connections only, failures recorded, never raised.
    async def unreachable():
        async with AsyncSessionLocal() as db:
            db.add(VirtConnection(name="dead", platform="nutanix", address="127.0.0.1", port=1,
                                  credential_id=people.cred["prism"], verify_tls=False))
            await db.commit()
    run(unreachable())
    summary = run(service.run_due())
    # "vc" was polled moments ago, so only the new connection is due.
    assert summary == {"polled": 1, "ok": 0, "failed": 1}
    dead, = rows(run, VirtConnection, name="dead")
    assert dead.last_ok is False and dead.last_error.startswith("Cannot read Prism")
    assert run(service.run_due())["polled"] == 0                 # not due again yet
    assert call(run, people.admin, "DELETE", f"/virt/connections/{c['id']}")[0] == 204
    assert actions(run, "virt_connection") == ["virt_connection.create", "virt_connection.delete"]
    assert actions(run, "virt.") == ["virt.connection.test", "virt.connection.poll"]


def test_xen_and_kvm_connections_through_the_service(run, people, monkeypatch):
    kvm._cpu_samples.clear()
    monkeypatch.setattr(kvm, "run_commands", lambda *a, **k: KVM_OUT)
    x = xapi_server()

    async def setup():
        async with AsyncSessionLocal() as db:
            db.add_all([
                VirtConnection(name="pool", platform="xen", address="127.0.0.1",
                               port=x.server_address[1], credential_id=people.cred["xapi"],
                               verify_tls=False),
                VirtConnection(name="kvm", platform="kvm", address="10.83.0.1",
                               credential_id=people.cred["ssh"]),
                VirtConnection(name="mismatch", platform="kvm", address="10.83.0.2",
                               credential_id=people.cred["snmp_v2c"]),
            ])
            await db.commit()
    run(setup())
    try:
        summary = run(service.run_due())
    finally:
        x.shutdown()
    assert summary == {"polled": 3, "ok": 2, "failed": 1}
    by = {c.name: c for c in rows(run, VirtConnection)}
    assert by["pool"].counts["vms"] == 1 and by["kvm"].counts["vms"] == 2
    assert by["mismatch"].last_error == "A kvm connection needs a credential of type ssh"
    names = sorted(h.name for h in rows(run, HypervisorHost))
    assert names == ["kvm01", "xen1"]
    # Worker writes are the system's, not anyone's audit trail.
    assert actions(run, "virt.") == [] and actions(run, "virt_connection") == []

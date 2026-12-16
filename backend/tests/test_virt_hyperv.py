"""Microsoft Hyper-V connector, its PowerShell session and the shared sync.

No Hyper-V host is involved: the session layer is checked against fake
pypsrp classes (what is sent, how), and the inventory, cluster and sync
logic against canned host data with `hyperv.run_host` replaced.
"""
import json
import logging
from types import SimpleNamespace

import httpx
import pytest
import requests
from fastapi import FastAPI
from pypsrp import exceptions as px
from pypsrp.complex_objects import GenericComplexObject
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
from app.virt import hyperv, load_connectors, service
from app.virt.base import AuthError, ConnectorError, Endpoint

SECRET = "Hv-Secr3t!pass-42"
USER = "LAB\\svc-nms"
G1, G2, G3, G4, G5 = (f"{i}a1b2c3d-0000-4000-8000-00000000000{i}" for i in range(1, 6))


# ── canned host data (what run_host returns) ────────────────────────────────

def kvp(os_name):
    return [f'<INSTANCE CLASSNAME="Msvm_KvpExchangeDataItem"><PROPERTY NAME="Data" TYPE="string">'
            f'<VALUE>{os_name}</VALUE></PROPERTY><PROPERTY NAME="Name" TYPE="string"><VALUE>OSName'
            f'</VALUE></PROPERTY></INSTANCE>']


def vm(gid, name, state, cpu=0, assigned=0, demand=0, dynamic=False, uptime="PT0S", procs=2):
    return {"VMId": gid, "Name": name, "State": state, "CPUUsage": cpu, "ProcessorCount": procs,
            "MemoryAssigned": assigned, "MemoryDemand": demand, "MemoryStartup": 2 * 2**30,
            "MemoryMinimum": 2**29, "MemoryMaximum": 8 * 2**30, "DynamicMemoryEnabled": dynamic,
            "Uptime": uptime, "Generation": 2, "Version": "10.0", "Status": "Operating normally",
            "IsClustered": True, "ReplicationState": "Disabled"}


def host(name, vms, nics=(), disks=(), vhds=(), kvps=(), cluster=None, nodes=None, address=None):
    return {
        "_address": address or f"10.90.0.{len(name)}",
        "os": [{"Caption": "Microsoft Windows Server 2022 Datacenter", "BuildNumber": "20348",
                "Version": "10.0.20348", "TotalVisibleMemorySize": 64 * 2**20,
                "FreePhysicalMemory": 16 * 2**20}],
        "cs": [{"Name": name.upper(), "Domain": "lab.local", "TotalPhysicalMemory": 64 * 2**30}],
        "cpu": [{"Name": "Intel Xeon Gold 6338", "NumberOfCores": 16, "NumberOfLogicalProcessors": 32,
                 "LoadPercentage": 20, "MaxClockSpeed": 2000},
                {"Name": "Intel Xeon Gold 6338", "NumberOfCores": 16, "NumberOfLogicalProcessors": 32,
                 "LoadPercentage": 40, "MaxClockSpeed": 2000}],
        "vmhost": [{"ComputerName": name.upper(), "LogicalProcessorCount": 64,
                    "FullyQualifiedDomainName": f"{name}.lab.local"}],
        "vms": list(vms), "nics": list(nics), "disks": list(disks), "vhds": list(vhds),
        "kvp": list(kvps), "cluster": cluster, "nodes": nodes,
    }


def standalone():
    return host("hv1", [
        vm(G1, "web01", "Running", cpu=12, assigned=4 * 2**30, demand=3 * 2**30, dynamic=True,
           uptime="P1DT2H3M4.5S", procs=4),
        vm(G2, "db01", "Off"),
        vm(G3, "saved01", "Saved"),
        vm(G4, "paused01", "Paused", cpu=0, assigned=2**30),
    ], nics=[
        {"VMId": G1, "Name": "Network Adapter", "MacAddress": "00155D000101", "SwitchName": "vSwitch",
         "IPAddresses": ["10.90.1.21", "fe80::1", "127.0.0.1"], "Status": "Ok"},
        {"VMId": G2, "Name": "Network Adapter", "MacAddress": "00155D000102", "SwitchName": "vSwitch",
         "IPAddresses": []},
    ], disks=[{"VMId": G1, "Path": r"C:\VMs\web01.vhdx", "ControllerType": "SCSI"}],
        vhds=[{"Path": r"C:\VMs\web01.vhdx", "Size": 60 * 2**30, "FileSize": 12 * 2**30,
               "VhdType": "Dynamic"}],
        kvps=[{"SystemName": G1.upper(), "GuestIntrinsicExchangeItems": kvp("Windows Server 2022 Standard")}])


def cluster_hosts():
    nodes = [{"Name": "HV1", "State": "Up"}, {"Name": "HV2", "State": "Up"},
             {"Name": "HV3", "State": "Down"}, {"Name": "HV4", "State": "Up"}]
    cl = [{"Name": "HVCL01", "Domain": "lab.local"}]
    return {
        "hv1.lab.local": host("hv1", [vm(G1, "web01", "Off")], cluster=cl, nodes=nodes),
        # Mid live migration web01 also shows on HV2, running there: that copy wins.
        "HV2.lab.local": host("hv2", [vm(G1, "web01", "Running", cpu=5, assigned=2**30, demand=2**29),
                                      vm(G2, "db01", "Running", cpu=1, assigned=2**30, demand=2**30)]),
        "HV4.lab.local": requests.exceptions.ConnectionError("refused"),
    }


@pytest.fixture
def fake_hosts(monkeypatch):
    state = SimpleNamespace(hosts={}, calls=[])

    def run_host(server, port, username, password, verify, endpoint, with_cluster):
        state.calls.append(SimpleNamespace(server=server, port=port, username=username, verify=verify,
                                           endpoint=endpoint, with_cluster=with_cluster))
        data = state.hosts.get(server)
        if data is None:
            raise requests.exceptions.ConnectionError("no route")
        if isinstance(data, Exception):
            raise data
        if password != SECRET:
            raise px.AuthenticationError("Failed to authenticate the user")
        return json.loads(json.dumps(data))
    monkeypatch.setattr(hyperv, "run_host", run_host)
    return state


def ep(address="hv1.lab.local", **options):
    return Endpoint(address=address, port=None, username=USER, verify_tls=True, options=options)


# ── API helpers ─────────────────────────────────────────────────────────────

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
            admin = User(username="hv-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="hv-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            web = Device(ip_address="10.90.1.21", hostname="web01", status="up")
            winrm = Credential(name="hv-cred", type="winrm", username=USER, password=encrypt_value(SECRET))
            ssh = Credential(name="ssh-cred", type="ssh", username="root", password=encrypt_value(SECRET))
            db.add_all([admin, op, web, winrm, ssh])
            await db.commit()
            for o in (admin, op):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, web=web.id, winrm=winrm.id, ssh=ssh.id)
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


# ── the PowerShell session layer ────────────────────────────────────────────

def _enum(text):
    o = GenericComplexObject()
    o.to_string = text
    o.property_sets = [2]
    return o


def _obj(**props):
    o = GenericComplexObject()
    o.adapted_properties = props
    return o


def test_session_is_https_negotiate_and_sends_only_fixed_cmdlets(monkeypatch):
    seen = SimpleNamespace(wsman=None, pool=None, commands=[])

    class FakeWSMan:
        def __init__(self, server, **kw):
            seen.wsman = dict(server=server, **kw)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class FakePool:
        def __init__(self, wsman, **kw):
            seen.pool = kw

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class FakePS:
        def __init__(self, pool):
            self.cmd, self.params, self.had_errors = None, {}, False

        def add_cmdlet(self, name):
            self.cmd = name
            return self

        def add_parameter(self, k, v):
            self.params[k] = v
            return self

        def add_script(self, *a, **k):
            raise AssertionError("script text must never be sent")

        def invoke(self):
            seen.commands.append((self.cmd, dict(self.params)))
            if self.cmd == "Get-VM":
                return [_obj(VMId="g1", Name="web01", State=_enum("Running"), Uptime="PT1H")]
            if self.cmd == "Get-VMHardDiskDrive":
                return [_obj(VMId="g1", Path="C:\\VMs\\a.vhdx")]
            if self.cmd == "Get-Cluster":
                self.had_errors = True          # not clustered
                return []
            return []

    monkeypatch.setattr("pypsrp.wsman.WSMan", FakeWSMan)
    monkeypatch.setattr("pypsrp.powershell.RunspacePool", FakePool)
    monkeypatch.setattr("pypsrp.powershell.PowerShell", FakePS)

    out = hyperv.run_host("hv1.lab.local", 5986, USER, SECRET, True, "NMS.HyperV.ReadOnly", True)
    w = seen.wsman
    assert w["ssl"] is True and w["auth"] == "negotiate" and w["cert_validation"] is True
    assert w["port"] == 5986 and w["no_proxy"] is True and w["reconnection_retries"] == 0
    assert w["connection_timeout"] == hyperv.CONNECT_TIMEOUT and w["read_timeout"] > w["operation_timeout"]
    assert seen.pool["configuration_name"] == "NMS.HyperV.ReadOnly"
    allowed = {c for _, c, _ in hyperv.HOST_COMMANDS + hyperv.CLUSTER_COMMANDS} | {"Get-VHD"}
    assert {c for c, _ in seen.commands} <= allowed
    assert ("Get-VHD", {"Path": ["C:\\VMs\\a.vhdx"]}) in seen.commands
    assert out["vms"] == [{"VMId": "g1", "Name": "web01", "State": "Running", "Uptime": "PT1H"}]
    assert out["cluster"] is None                                        # failed command → None

    # Verification off is passed through; no endpoint means the default one.
    hyperv.run_host("hv1.lab.local", 5986, USER, SECRET, False, None, False)
    assert seen.wsman["cert_validation"] is False and seen.pool["configuration_name"] == "Microsoft.PowerShell"
    assert not any(c == "Get-Cluster" for c, _ in seen.commands[-9:])

    # Without Get-VM rights there is nothing to report.
    orig = FakePS.invoke

    def denied(self):
        if self.cmd == "Get-VM":
            self.had_errors = True
            return []
        return orig(self)
    monkeypatch.setattr(FakePS, "invoke", denied)
    with pytest.raises(ConnectorError) as e:
        hyperv.run_host("hv1.lab.local", 5986, USER, SECRET, True, None, False)
    assert "Get-VM" in str(e.value) and not isinstance(e.value, AuthError)


def test_library_errors_become_safe_messages():
    c = lambda e: hyperv.classify(e, "hv1.lab.local", 5986)  # noqa: E731
    for e in (px.AuthenticationError("bad"), px.WinRMTransportError("http", 401, "Unauthorized")):
        assert isinstance(c(e), AuthError) and str(c(e)) == "Hyper-V refused the user name or password"
    assert "TLS certificate" in str(c(requests.exceptions.SSLError("CERTIFICATE_VERIFY_FAILED")))
    assert str(c(requests.exceptions.ConnectionError("x"))) == "Cannot reach WinRM on hv1.lab.local:5986"
    assert "did not answer in time" in str(c(requests.exceptions.ReadTimeout("x")))
    assert "JEA endpoint was not found" in str(c(px.WSManFaultError(
        2150858770, "hv1", "The WS-Management service cannot process the request. Cannot find the "
        "NMS.X session configuration", "", "", "")))
    assert "Access denied" in str(c(px.WSManFaultError(5, "hv1", "Access is denied.", "", "", "")))
    assert "refused the account" in str(c(px.WinRMTransportError("http", 403, "Forbidden")))
    for e in (requests.exceptions.SSLError("x"), requests.exceptions.ConnectionError("x"),
              px.WSManFaultError(5, "hv1", "Access is denied.", "", "", "")):
        assert not isinstance(c(e), AuthError)
    # A message never carries the exception text, which could hold anything.
    assert SECRET not in str(c(RuntimeError(f"boom {SECRET}")))


def test_plain_and_value_parsing():
    assert hyperv.plain(_obj(State=_enum("Saved"), N=3, L=["a", "b"])) == {"State": "Saved", "N": 3, "L": ["a", "b"]}
    assert hyperv.duration_seconds("P1DT2H3M4.5S") == 93784 and hyperv.duration_seconds("PT0S") == 0
    assert hyperv.duration_seconds("PT45S") == 45 and hyperv.duration_seconds("junk") is None
    assert hyperv.kvp_items({"GuestIntrinsicExchangeItems": kvp("Ubuntu 24.04")}) == {"OSName": "Ubuntu 24.04"}
    # No XML parser: an entity is just text.
    evil = {"GuestIntrinsicExchangeItems": ['<!DOCTYPE x [<!ENTITY a "aaaa">]><PROPERTY NAME="Name"><VALUE>&a;'
                                            '</VALUE></PROPERTY><PROPERTY NAME="Data"><VALUE>x</VALUE></PROPERTY>']}
    assert hyperv.kvp_items(evil) == {"&a;": "x"}


# ── connector: hosts, VMs, clusters ─────────────────────────────────────────

def test_standalone_host_and_vms(run, fake_hosts):
    assert load_connectors()["hyperv"].credential_type == "winrm"
    fake_hosts.hosts["hv1.lab.local"] = standalone()
    inv = run(hyperv.HyperVConnector().collect(ep(jea_endpoint="NMS.HyperV.ReadOnly"), SECRET))
    call_, = fake_hosts.calls
    assert call_.port == 5986 and call_.endpoint == "NMS.HyperV.ReadOnly" and call_.verify is True
    assert inv.clusters == [] and inv.unreachable_hosts == set()

    h, = inv.hosts
    assert (h.external_id, h.name, h.state, h.cluster_external_id) == ("hv1", "HV1", "connected", None)
    assert h.version == "Microsoft Windows Server 2022 Datacenter (build 20348)"
    assert h.cpu_cores == 64 and h.cpu_pct == 30.0 and h.cpu_mhz == 2000
    assert h.memory_bytes == 64 * 2**30 and h.memory_pct == 75.0
    assert h.detail["available_memory_bytes"] == 16 * 2**30 and h.detail["physical_cores"] == 32
    assert h.detail["sockets"] == 2 and h.address == "10.90.0.3"

    vms = {v.name: v for v in inv.vms}
    web = vms["web01"]
    assert web.external_id == G1 and web.host_external_id == "hv1" and web.power_state == "on"
    assert web.cpu_pct == 12.0 and web.memory_pct == 75.0 and web.vcpus == 4
    assert web.memory_bytes == 4 * 2**30 and web.guest_os == "Windows Server 2022 Standard"
    assert web.ip_addresses == ["10.90.1.21"] and web.detail["ip_source"] == "integration services"
    assert web.disk_bytes == 60 * 2**30 and web.detail["disks"][0]["vhd_type"] == "Dynamic"
    assert web.detail["uptime_seconds"] == 93784 and web.detail["kind"] == "vm"
    dm = web.detail["dynamic_memory"]
    assert dm["enabled"] is True and dm["minimum_bytes"] == 2**29 and dm["demand_bytes"] == 3 * 2**30
    assert web.detail["nics"][0]["switch"] == "vSwitch"

    db01 = vms["db01"]
    assert db01.power_state == "off" and db01.cpu_pct is None and db01.memory_pct is None
    assert db01.ip_addresses == [] and db01.detail["ip_source"] == "unavailable"
    assert db01.memory_bytes == 2 * 2**30 and db01.detail["dynamic_memory"]["minimum_bytes"] is None
    assert vms["saved01"].power_state == "suspended" and vms["saved01"].detail["state"] == "Saved"
    assert vms["paused01"].power_state == "suspended" and vms["paused01"].cpu_pct is None
    assert inv.counts() == {"clusters": 0, "hosts": 1, "vms": 4, "vms_on": 1}


def test_cluster_nodes_down_unreachable_and_migration(run, fake_hosts):
    fake_hosts.hosts.update(cluster_hosts())
    inv = run(hyperv.HyperVConnector().collect(ep(), SECRET))
    cl, = inv.clusters
    assert cl.external_id == "hvcl01" and [n["state"] for n in cl.detail["nodes"]] == ["Up", "Up", "Down", "Up"]
    hosts = {h.external_id: h for h in inv.hosts}
    assert set(hosts) == {"hv1", "hv2", "hv3", "hv4"}
    assert {h.cluster_external_id for h in inv.hosts} == {"hvcl01"}
    assert hosts["hv2"].state == "connected" and hosts["hv3"].state == "disconnected"
    assert hosts["hv4"].state == "unreachable" and "Cannot reach WinRM" in hosts["hv4"].detail["error"]
    assert inv.unreachable_hosts == {"hv3", "hv4"}
    # Nodes are reached by their cluster DNS name; a down node is not even tried.
    assert [c.server for c in fake_hosts.calls] == ["hv1.lab.local", "HV2.lab.local", "HV4.lab.local"]
    assert [c.with_cluster for c in fake_hosts.calls] == [True, False, False]
    vms = {v.name: v for v in inv.vms}
    assert vms["web01"].host_external_id == "hv2" and vms["web01"].power_state == "on"
    assert vms["db01"].host_external_id == "hv2" and len(inv.vms) == 2


def test_connector_failures_and_input_checks(run, fake_hosts):
    c = hyperv.HyperVConnector()
    with pytest.raises(AuthError):
        fake_hosts.hosts["hv1.lab.local"] = standalone()
        run(c.collect(ep(), "wrong"))
    with pytest.raises(ConnectorError) as e:
        run(c.collect(ep("nowhere.lab.local"), SECRET))
    assert str(e.value) == "Cannot reach WinRM on nowhere.lab.local:5986"
    fake_hosts.hosts["hv1.lab.local"] = requests.exceptions.SSLError("self signed")
    with pytest.raises(ConnectorError) as e:
        run(c.collect(ep(), SECRET))
    assert "TLS certificate" in str(e.value)
    fake_hosts.calls = []
    for bad_user in ("", "a b", "LAB\\x\\y", "x@y@z"):
        with pytest.raises(ConnectorError):
            run(c.collect(Endpoint("hv1.lab.local", None, bad_user, True), SECRET))
    with pytest.raises(ConnectorError):
        run(c.collect(ep(), "pass\r\nX: 1"))
    with pytest.raises(ConnectorError):
        run(c.collect(ep(jea_endpoint="x; Remove-VM *"), SECRET))
    assert fake_hosts.calls == []                                      # nothing was sent


# ── through the API and the shared sync ─────────────────────────────────────

def test_api_poll_sync_new_deleted_migrated_and_stale_vms(run, people, fake_hosts, caplog):
    caplog.set_level(logging.DEBUG)
    body = {"name": "hv-lab", "platform": "hyperv", "address": "hv1.lab.local",
            "credential_id": people.winrm, "options": {"jea_endpoint": "NMS.HyperV.ReadOnly"}}
    assert call(run, people.admin, "POST", "/virt/connections", body | {"credential_id": people.ssh})[0] == 422
    assert call(run, people.admin, "POST", "/virt/connections", body | {"options": {"jea_endpoint": "a b"}})[0] == 422
    assert call(run, people.admin, "POST", "/virt/connections", body | {"options": {"x": 1}})[0] == 422
    st, conn = call(run, people.admin, "POST", "/virt/connections", body)
    assert st == 201 and conn["options"] == {"jea_endpoint": "NMS.HyperV.ReadOnly"} and conn["port"] is None
    cid = conn["id"]

    # 1. Cluster poll: four nodes, one down, one unreachable.
    fake_hosts.hosts.update(cluster_hosts())
    st, res = call(run, people.op, "POST", f"/virt/connections/{cid}/poll")
    assert res["ok"] is True and res["hosts"] == 4 and res["vms"] == 2
    web, = rows(run, VirtualMachine, name="web01")
    hv2, = rows(run, HypervisorHost, external_id="hv2")
    assert web.host_id == hv2.id and web.power_state == "on"
    (cl,) = rows(run, Cluster)
    assert cl.rollup["hosts"] == 4 and cl.rollup["hosts_connected"] == 2

    # 2. HV4 comes back with a VM that was on it all along; web01 live-migrates
    #    to HV4; a new VM appears; db01 is deleted.
    hosts = cluster_hosts()
    hosts["HV2.lab.local"] = host("hv2", [vm(G5, "new01", "Running", cpu=3, assigned=2**30, demand=2**29)])
    hosts["HV4.lab.local"] = host("hv4", [vm(G1, "web01", "Running", cpu=9, assigned=2**30, demand=2**29),
                                          vm(G4, "app04", "Off")])
    fake_hosts.hosts = hosts
    st, res = call(run, people.op, "POST", f"/virt/connections/{cid}/poll")
    assert res["ok"] is True and res["vms"] == 3          # web01 (deduplicated), new01, app04
    web2, = rows(run, VirtualMachine, name="web01")
    hv4, = rows(run, HypervisorHost, external_id="hv4")
    assert web2.id == web.id and web2.host_id == hv4.id                 # same VM, new host
    assert rows(run, VirtualMachine, name="db01") == []                 # deleted VM removed
    assert rows(run, VirtualMachine, name="new01")[0].power_state == "on"

    # 3. HV4 becomes unreachable: its VMs are kept, as last known and stale.
    hosts["HV4.lab.local"] = requests.exceptions.ConnectTimeout("timeout")
    st, res = call(run, people.op, "POST", f"/virt/connections/{cid}/poll")
    assert res["ok"] is True
    app04, = rows(run, VirtualMachine, name="app04")
    assert app04.power_state == "unknown" and app04.detail["stale"] is True
    st, tree = call(run, people.op, "GET", "/virt/tree")
    assert '"stale": true' in json.dumps(tree) and '"kind": "vm"' in json.dumps(tree)
    hv4, = rows(run, HypervisorHost, external_id="hv4")
    assert hv4.state == "unreachable" and "did not answer in time" in hv4.detail["error"]

    # 4. The connection's own host is unreachable: the poll fails and keeps everything.
    before = sorted(v.name for v in rows(run, VirtualMachine))
    fake_hosts.hosts["hv1.lab.local"] = requests.exceptions.ConnectionError("down")
    st, res = call(run, people.op, "POST", f"/virt/connections/{cid}/poll")
    assert res == {"ok": False, "error": "Cannot reach WinRM on hv1.lab.local:5986"}
    assert sorted(v.name for v in rows(run, VirtualMachine)) == before
    assert SECRET not in caplog.text


def test_three_refused_logins_pause_hyperv_until_test(run, people, fake_hosts):
    fake_hosts.hosts["hv1.lab.local"] = standalone()

    async def add():
        async with AsyncSessionLocal() as db:
            db.add(VirtConnection(name="hv-b", platform="hyperv", address="hv1.lab.local",
                                  credential_id=people.winrm, options={}))
            await db.commit()
    run(add())
    set_secret(run, people.winrm, "Expired-1")
    for n in (1, 2, 3):
        make_due(run, "hv-b")
        assert run(service.run_due()) == {"polled": 1, "ok": 0, "failed": 1}
        c, = rows(run, VirtConnection, name="hv-b")
        assert c.counts["auth_failures"] == n and c.last_error == "Hyper-V refused the user name or password"
    make_due(run, "hv-b")
    fake_hosts.calls = []
    assert run(service.run_due())["polled"] == 0 and fake_hosts.calls == []
    set_secret(run, people.winrm, SECRET)
    st, res = call(run, people.admin, "POST", f"/virt/connections/{c.id}/test")
    assert res["ok"] is True and res["vms"] == 4
    assert "auth_failures" not in rows(run, VirtConnection, name="hv-b")[0].counts
    assert run(service.run_due())["ok"] == 1
    web, = rows(run, VirtualMachine, name="web01")
    assert web.device_id == people.web                                 # linked by guest IP

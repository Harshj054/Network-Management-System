"""Phase 6: discovery inputs (Task 6.1, RFP #1, #4) and continuous L2/L3
topology (Task 6.2, RFP #2, #29).

Custom fields in devices.attributes["custom"], CSV import with mapped
columns, SNMPv3 against a real agent, protocol/service probes against
local fake servers, LLDP/CDP/FDP/SONMP/FDB parsing and link confidence,
upsert/age-out of discovered links, subnets and the schedule API.
"""
import asyncio
import shutil
import socket
import subprocess
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from pysnmp.proto.rfc1902 import Integer, IpAddress, OctetString
from sqlalchemy import select, text

import discovery_probes as DP
import topology_discovery as TD
from app import audit
from app.api.deps import get_current_user
from app.api.routes import custom_fields as cf_routes
from app.api.routes import devices as device_routes
from app.api.routes import discovery as discovery_routes
from app.api.routes import services as service_routes
from app.api.routes import topology as topology_routes
from app.core.custom_fields import merge_vendor_attrs
from app.core.database import AsyncSessionLocal
from app.core.security import encrypt_value, hash_password
from app.models.audit_event import AuditEvent
from app.models.credential import Credential
from app.models.device import Device
from app.models.device_credential import device_credentials
from app.models.discovery import DeviceService, MacForwardingEntry, Subnet, TopologySettings
from app.models.topology_link import TopologyLink
from app.models.user import User
from app.snmp.auth import SnmpAuth, as_str, get as snmp_get

ROUTERS = [cf_routes.router, device_routes.router, discovery_routes.router,
           service_routes.router, topology_routes.router]


@pytest.fixture
def people(run):
    async def go():
        async with AsyncSessionLocal() as db:
            admin = User(username="p6-admin", role="admin", is_active=True,
                         hashed_password=hash_password("Admin-pass-1"))
            op = User(username="p6-op", role="operator", is_active=True,
                      hashed_password=hash_password("Oper-pass-1"))
            aud = User(username="p6-aud", role="auditor", is_active=True,
                       hashed_password=hash_password("Audi-pass-1"))
            devs = [Device(ip_address=f"10.60.0.{i}", hostname=f"dev{i}", status="up",
                           attributes={"Serial": f"S{i}"}) for i in range(1, 5)]
            db.add_all([admin, op, aud, *devs])
            await db.commit()
            for o in (admin, op, aud):
                await db.refresh(o)
            return SimpleNamespace(admin=admin, op=op, aud=aud, devs=[d.id for d in devs])
    return run(go())


def call(run, user, method, path, body=None, params=None):
    app = FastAPI()
    for r in ROUTERS:
        app.include_router(r)

    async def as_user():
        audit.set_actor(audit.AuditActor(type="user", id=user.id, name=user.username))
        return user
    app.dependency_overrides[get_current_user] = as_user

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.request(method, path, json=body, params=params)
            return r.status_code, (r.json() if r.content else None)
    return run(go())


def actions(run, prefix):
    async def go():
        async with AsyncSessionLocal() as db:
            return [(e.action, e.detail) for e in (await db.execute(
                select(AuditEvent).where(AuditEvent.action.like(f"{prefix}%"))
                .order_by(AuditEvent.seq))).scalars()]
    return run(go())


@pytest.fixture(scope="module")
def snmp_agent(tmp_path_factory):
    """net-snmp with a v2c community and a v3 authPriv user on a free port."""
    if not shutil.which("snmpd"):
        pytest.skip("snmpd not installed")
    d = tmp_path_factory.mktemp("snmpd6")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    (d / "snmpd.conf").write_text(
        "rocommunity p6test 127.0.0.1\n"
        'createUser p6user SHA "auth-pass-123" AES "priv-pass-123"\n'
        "rouser p6user priv\nsysLocation pytest-lab\n")
    proc = subprocess.Popen(["snmpd", "-f", "-Lo", "-C", "-c", str(d / "snmpd.conf"), "-r",
                             "-p", str(d / "pid"), f"--persistentDir={d}",
                             f"udp:127.0.0.1:{port}"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)
    if proc.poll() is not None:
        pytest.skip("snmpd did not start")
    yield port
    proc.terminate()
    proc.wait(5)


V3 = dict(version="3", user="p6user", auth_key="auth-pass-123", auth_protocol="SHA",
          priv_key="priv-pass-123", priv_protocol="AES", level="authPriv")


# ── 6.1 custom fields ───────────────────────────────────────────────────────

def test_custom_fields_live_under_attributes_custom_and_survive_the_poller(run, people):
    st, f = call(run, people.op, "POST", "/inventory/fields", {"label": "Rack"})
    assert st == 403
    st, f = call(run, people.admin, "POST", "/inventory/fields",
                 {"label": "Rack unit", "field_type": "number", "csv_aliases": ["RU"]})
    assert st == 201 and f["key"] == "rack_unit"
    st, _ = call(run, people.admin, "POST", "/inventory/fields",
                 {"label": "Tier", "field_type": "choice", "choices": ["Gold", "Silver"]})
    assert st == 201
    dev = people.devs[0]
    st, body = call(run, people.op, "PUT", f"/devices/{dev}",
                    {"custom_fields": {"rack_unit": "42", "tier": "gold"}})
    assert st == 200
    assert body["custom_fields"] == {"rack_unit": 42, "tier": "Gold"}
    assert body["attributes"] == {"Serial": "S1"}            # vendor facts only
    st, err = call(run, people.op, "PUT", f"/devices/{dev}", {"custom_fields": {"tier": "Bronze"}})
    assert st == 422 and "Gold" in err["detail"]
    st, err = call(run, people.op, "PUT", f"/devices/{dev}", {"custom_fields": {"nope": 1}})
    assert st == 422
    assert actions(run, "device.custom_fields")[0][1]["changes"]["tier"] == {"old": None, "new": "Gold"}

    # The poller replaces vendor facts wholesale, but never the custom namespace.
    from app.collection.apply import apply_vendor

    async def poll():
        async with AsyncSessionLocal() as db:
            d = await db.get(Device, dev)
            assert apply_vendor(d, {"attributes": {"Serial": "NEW"}})
            await db.commit()
            return (await db.get(Device, dev)).attributes
    attrs = run(poll())
    assert attrs == {"Serial": "NEW", "custom": {"rack_unit": 42, "tier": "Gold"}}
    assert merge_vendor_attrs({"custom": {"a": 1}, "x": "1"}, {"y": "2"}) == {"y": "2", "custom": {"a": 1}}

    # Inventory: filter, sort, row field.
    call(run, people.op, "PUT", f"/devices/{people.devs[1]}", {"custom_fields": {"rack_unit": 7}})
    st, page = call(run, people.op, "GET", "/devices/query",
                    params={"column_filters": '{"cf.tier": "gol"}', "status": "all"})
    assert st == 200 and [i["id"] for i in page["items"]] == [dev]
    assert page["items"][0]["custom_fields"]["tier"] == "Gold"
    st, page = call(run, people.op, "GET", "/devices/query",
                    params={"sort": "cf.rack_unit", "order": "desc", "status": "all"})
    assert [i["id"] for i in page["items"]][:2] == [people.devs[1], dev]   # "7" > "42" as text

    # Deleting the definition clears every value.
    st, fields = call(run, people.op, "GET", "/inventory/fields")
    tier = next(f for f in fields if f["key"] == "tier")
    assert tier["used_by"] == 1
    assert call(run, people.admin, "DELETE", f"/inventory/fields/{tier['id']}")[0] == 204
    st, d = call(run, people.op, "GET", f"/devices/{dev}")
    assert d["custom_fields"] == {"rack_unit": 42}


def test_csv_mapping_and_import_of_standard_and_custom_columns(run, people):
    call(run, people.admin, "POST", "/inventory/fields",
         {"label": "Owner", "csv_aliases": ["Responsible team"]})
    st, prev = call(run, people.op, "POST", "/inventory/fields/csv/preview",
                    {"headers": ["IP Address", "Name", "Lat", "Lng", "Site",
                                 "Responsible team", "Junk"]})
    assert st == 200
    assert prev["mapping"] == {"IP Address": "ip", "Name": "display_name", "Lat": "latitude",
                               "Lng": "longitude", "Site": "site",
                               "Responsible team": "cf:owner", "Junk": None}
    rows = [
        {"ip": "10.60.0.1", "values": {"display_name": "Core-1", "latitude": "12.97",
                                       "longitude": "77.59", "site": "Bangalore DC",
                                       "cf:owner": "NetOps"}},
        {"ip": "10.60.0.2", "values": {"latitude": "123", "cf:owner": "x"}},
        {"ip": "10.99.9.9", "values": {"cf:owner": "ghost"}},
        {"ip": "not-an-ip", "values": {}},
    ]
    st, res = call(run, people.op, "POST", "/inventory/fields/import", {"rows": rows})
    assert st == 200
    assert res["updated"] == 1 and res["unknown_ips"] == ["10.99.9.9"]
    assert res["sites_created"] == 1 and res["error_count"] == 2
    st, d = call(run, people.op, "GET", f"/devices/{people.devs[0]}")
    # An operator cannot rename; coordinates, site and custom values apply.
    assert d["display_name"] is None and d["latitude"] == 12.97 and d["site_id"]
    assert d["custom_fields"] == {"owner": "NetOps"}
    assert actions(run, "inventory.fields.import")[0][1]["updated"] == 1


def test_scan_applies_csv_columns_and_detects_services(run, people, monkeypatch):
    """A CSV scan of 127.0.0.1 with a custom column and service detection on."""
    call(run, people.admin, "POST", "/inventory/fields", {"label": "Asset tag"})
    import discovery_worker
    seen = {}
    res = run(discovery_worker.run_scan(
        "127.0.0.1", csv_rows=[{"ip": "127.0.0.1", "values": {"cf:asset_tag": "A-100",
                                                               "location": "Lab"}}],
        detect_services=True, on_probing=lambda n: seen.setdefault("probing", n),
        on_csv_applied=lambda r: seen.setdefault("csv", r)))
    assert res[0]["status"] == "up" and seen["probing"] == 1
    assert seen["csv"]["updated"] == 1
    assert res[0]["services"], "127.0.0.1 offers at least one probed service"

    async def check():
        async with AsyncSessionLocal() as db:
            d = (await db.execute(select(Device).where(Device.ip_address == "127.0.0.1"))).scalar_one()
            svcs = (await db.execute(select(DeviceService).where(DeviceService.device_id == d.id))
                    ).scalars().all()
            return d, svcs
    d, svcs = run(check())
    assert d.custom_fields == {"asset_tag": "A-100"} and d.location == "Lab"
    assert {s.service for s in svcs} == set(res[0]["services"])

    # The scan endpoint refuses unknown CSV targets before anything starts.
    st, err = call(run, people.op, "POST", "/discovery/scan",
                   {"method": "csv", "targets": ["10.1.1.1"],
                    "csv_rows": [{"ip": "10.1.1.1", "values": {"cf:missing": "1"}}]})
    assert st == 422 and "cf:missing" in err["detail"]


# ── 6.1 SNMPv3 and protocol probes ──────────────────────────────────────────

def test_snmpv3_credential_reads_a_real_agent_and_a_wrong_key_does_not(run, snmp_agent):
    cred = SimpleNamespace(type="snmp_v3", username="p6user", id=9,
                           password=encrypt_value("auth-pass-123"), auth_protocol="SHA",
                           priv_password=encrypt_value("priv-pass-123"), priv_protocol="AES",
                           security_level="authPriv", context_name=None, community_string=None)
    from app.core.security import decrypt_value
    auth = SnmpAuth.from_credential(cred, decrypt_value)
    assert auth.version == "3" and auth.priv_key == "priv-pass-123"
    got = run(snmp_get("127.0.0.1", auth, ["1.3.6.1.2.1.1.6.0"], port=snmp_agent))
    assert as_str(got["1.3.6.1.2.1.1.6.0"]) == "pytest-lab"
    bad = SnmpAuth(**{**V3, "priv_key": "wrong-priv-99"})
    got = run(snmp_get("127.0.0.1", bad, ["1.3.6.1.2.1.1.6.0"], port=snmp_agent,
                       timeout=1, retries=0))
    assert got["1.3.6.1.2.1.1.6.0"] is None
    # Engine discovery (no credential at all) identifies the agent.
    info = run(DP.probe_snmpv3("127.0.0.1", snmp_agent))
    assert info["vendor"] == "Net-SNMP" and info["enterprise"] == 8072


@pytest.fixture
def fake_servers(run, loop):
    """Local listeners that speak just enough of each protocol."""
    servers, ports = [], {}

    def ldap_reply():
        entry = DP.tlv(0x64, DP.ber_octets(b"") + DP.ber_seq(
            DP.ber_seq(DP.ber_octets(b"defaultNamingContext"),
                       DP.tlv(0x31, DP.ber_octets(b"DC=corp,DC=example"))),
            DP.ber_seq(DP.ber_octets(b"domainControllerFunctionality"),
                       DP.tlv(0x31, DP.ber_octets(b"7"))),
            DP.ber_seq(DP.ber_octets(b"dnsHostName"),
                       DP.tlv(0x31, DP.ber_octets(b"dc1.corp.example")))))
        done = DP.tlv(0x65, DP.tlv(0x0A, b"\x00") + DP.ber_octets(b"") + DP.ber_octets(b""))
        return DP.ber_seq(DP.ber_int(1), entry) + DP.ber_seq(DP.ber_int(1), done)

    def http(path, reader_line):
        if b"/openapi.json" in reader_line:
            return (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n"
                    b'{"openapi":"3.0.0"}')
        if b"?wsdl" in reader_line:
            return (b"HTTP/1.1 200 OK\r\nContent-Type: text/xml\r\n\r\n"
                    b'<?xml version="1.0"?><wsdl:definitions/>')
        return b"HTTP/1.1 200 OK\r\nServer: fake-web\r\nContent-Type: text/html\r\n\r\n<title>Hi</title>"

    async def handler(kind, reader, writer):
        try:
            if kind == "ssh":
                writer.write(b"SSH-2.0-FakeSSH_1.0\r\n")
            elif kind == "smtp":
                writer.write(b"220 mail.example ESMTP\r\n")
                await reader.readline()
                writer.write(b"250-mail.example\r\n250-STARTTLS\r\n250 SIZE 1000\r\n")
            elif kind == "pop3":
                writer.write(b"+OK POP3 ready\r\n")
            elif kind == "http":
                line = await reader.readline()
                writer.write(http("", line))
            elif kind == "winrm":
                await reader.readline()
                writer.write(b"HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Negotiate\r\n"
                             b"Content-Length: 0\r\n\r\n")
            elif kind == "wmi":
                data = await reader.read(72)
                if data[:3] == bytes([5, 0, 11]):
                    writer.write(bytes([5, 0, 12, 3]) + b"\x00" * 56)
            elif kind == "jmx":
                if (await reader.read(7)).startswith(b"JRMI"):
                    writer.write(b"\x4e\x00\x09127.0.0.1\x00\x00\x04\xd2")
            elif kind == "ldap":
                await reader.read(1024)
                writer.write(ldap_reply())
            elif kind == "telnet":
                writer.write(bytes([255, 251, 1]) + b"login: ")
            await writer.drain()
            await asyncio.sleep(0.2)
        finally:
            writer.close()

    async def start():
        for kind in ("ssh", "smtp", "pop3", "http", "winrm", "wmi", "jmx", "ldap", "kerberos",
                     "telnet"):
            srv = await asyncio.start_server(lambda r, w, k=kind: handler(k, r, w), "127.0.0.1", 0)
            servers.append(srv)
            ports[kind] = srv.sockets[0].getsockname()[1]
    run(start())
    yield ports
    for s in servers:
        s.close()


def test_protocol_probes_recognise_each_service_and_the_domain_controller(run, fake_servers):
    p = fake_servers
    ports = [("ssh", p["ssh"]), ("smtp", p["smtp"]), ("pop3", p["pop3"]), ("http", p["http"]),
             ("winrm", p["winrm"]), ("wmi", p["wmi"]), ("jmx", p["jmx"]), ("ldap", p["ldap"]),
             ("kerberos", p["kerberos"]), ("telnet", p["telnet"]),
             ("ssh", p["http"])]                   # an HTTP server on an SSH port is not SSH
    res = run(DP.probe_host("127.0.0.1", ports=ports, snmpv3=False))
    found = {(s["service"], s["port"]): s for s in res["services"]}
    assert ("ssh", p["ssh"]) in found and found[("ssh", p["ssh"])]["banner"].startswith("SSH-2.0-Fake")
    assert ("ssh", p["http"]) not in found
    assert found[("smtp", p["smtp"])]["detail"]["ehlo"] == ["STARTTLS", "SIZE 1000"]
    assert ("pop3", p["pop3"]) in found and ("telnet", p["telnet"]) in found
    assert found[("http", p["http"])]["detail"]["title"] == "Hi"
    assert ("rest", p["http"]) in found and ("soap", p["http"]) in found
    assert found[("winrm", p["winrm"])]["detail"]["auth"] == "Negotiate"
    assert ("wmi", p["wmi"]) in found and ("jmx", p["jmx"]) in found
    ldap = found[("ldap", p["ldap"])]
    assert ldap["detail"]["defaultNamingContext"] == "DC=corp,DC=example"
    assert ldap["banner"] == "dc1.corp.example"
    assert {"domain_controller", "windows_management", "java_application", "mail",
            "web_service"} <= set(res["roles"])

    # Bounded: never more connections in flight than the semaphore allows.
    inflight, peak = 0, 0
    real_open = DP._open

    async def counting_open(*a, **kw):
        nonlocal inflight, peak
        inflight += 1
        peak = max(peak, inflight)
        try:
            await asyncio.sleep(0.01)
            return await real_open(*a, **kw)
        finally:
            inflight -= 1
    DP._open = counting_open
    try:
        run(DP.probe_hosts(["127.0.0.1"] * 6, ports=ports, snmpv3=False, web_services=False))
    finally:
        DP._open = real_open
    assert peak <= DP.PROBE_CONCURRENCY


def test_services_api_saves_and_replaces_results_and_is_audited(run, people, monkeypatch):
    dev = people.devs[0]
    results = [
        {"ip": "x", "roles": ["domain_controller"], "services": [
            {"service": "ldap", "port": 389, "transport": "tcp", "banner": "dc1", "detail": {}},
            {"service": "kerberos", "port": 88, "transport": "tcp", "banner": None, "detail": {}}]},
        {"ip": "x", "roles": [], "services": [
            {"service": "ssh", "port": 22, "transport": "tcp", "banner": "SSH-2.0", "detail": {}}]},
    ]

    async def fake_probe(ip, **kw):
        return results.pop(0)
    monkeypatch.setattr(DP, "probe_host", fake_probe)
    assert call(run, people.aud, "POST", f"/devices/{dev}/services/scan")[0] == 403
    st, body = call(run, people.op, "POST", f"/devices/{dev}/services/scan")
    assert st == 200 and body["roles"] == ["domain_controller"]
    assert {s["service"] for s in body["services"]} == {"ldap", "kerberos"}
    st, body = call(run, people.op, "POST", f"/devices/{dev}/services/scan")
    assert [s["service"] for s in body["services"]] == ["ssh"]       # stale ones dropped
    st, summary = call(run, people.aud, "GET", "/discovery/services", params={"service": "ssh"})
    assert summary["counts"] == {"ssh": 1} and summary["devices"][0]["device_id"] == dev
    assert [a for a, _ in actions(run, "device.services")] == ["device.services.scan"] * 2


# ── 6.2 topology parsing and links ──────────────────────────────────────────

def _row(base, idx, value):
    return (f"{TD.OID[base]}.{idx}", value)


def _raw(**tables):
    return {k: tables.get(k, []) for k in TD.OID}


SW_MACS = {"sw1": "00:11:22:33:44:01", "sw2": "00:11:22:33:44:02"}


def switch1():
    """sw1 (10.60.0.1): LLDP to sw2 by mgmt IP, CDP to dev3 by name, an edge
    port with dev4's MAC, an uplink full of MACs, ARP, a subnet, a gateway."""
    mac4 = "aa:bb:cc:00:00:04"
    many = [f"aa:bb:cc:00:01:{i:02x}" for i in range(10)]
    fdb_rows, arp_rows = [], []
    for m in [mac4, *many]:
        idx = ".".join(str(int(x, 16)) for x in m.split(":"))
        port = 5 if m == mac4 else 48
        fdb_rows.append(_row("qfdb_port", f"10.{idx}", Integer(port)))
    arp_rows.append(_row("arp", "3.10.60.0.4", OctetString(hexValue=mac4.replace(":", ""))))
    arp_rows.append(_row("arp", "3.10.60.0.9", OctetString(hexValue="aabbcc000009")))
    return _raw(
        if_name=[_row("if_name", 1, OctetString("Gi1/0/1")), _row("if_name", 5, OctetString("Gi1/0/5")),
                 _row("if_name", 48, OctetString("Gi1/0/48"))],
        if_mac=[_row("if_mac", 1, OctetString(hexValue=SW_MACS["sw1"].replace(":", "")))],
        lldp_sys_name=[_row("lldp_sys_name", "0.1.1", OctetString("sw2.corp"))],
        lldp_port_desc=[_row("lldp_port_desc", "0.1.1", OctetString("ge-0/0/1"))],
        lldp_chassis=[_row("lldp_chassis", "0.1.1", OctetString(hexValue="001122334402"))],
        lldp_man_addr=[_row("lldp_man_addr", "0.1.1.1.4.10.60.0.2", Integer(2))],
        cdp_device_id=[_row("cdp_device_id", "5.1", OctetString("dev3(FOC1234)"))],
        cdp_port=[_row("cdp_port", "5.1", OctetString("Gi0/0"))],
        cdp_address=[_row("cdp_address", "5.1", OctetString(hexValue="0a3c0063"))],
        sonmp_ip=[_row("sonmp_ip", "0.0.10.60.0.1.0", IpAddress("10.60.0.1"))],
        bridge_ifindex=[_row("bridge_ifindex", 5, Integer(5)), _row("bridge_ifindex", 48, Integer(48))],
        qfdb_port=fdb_rows, arp=arp_rows,
        ip_mask=[_row("ip_mask", "10.60.0.1", IpAddress("255.255.255.0")),
                 _row("ip_mask", "127.0.0.1", IpAddress("255.0.0.0"))],
        route_next_hop=[_row("route_next_hop", "0.0.0.0", IpAddress("10.60.0.254")),
                        _row("route_next_hop", "172.16.0.0", IpAddress("10.60.0.2"))],
        route_mask=[_row("route_mask", "0.0.0.0", IpAddress("0.0.0.0")),
                    _row("route_mask", "172.16.0.0", IpAddress("255.255.0.0"))],
        route_type=[_row("route_type", "172.16.0.0", Integer(4))],
    )


def switch2():
    """sw2 (10.60.0.2): FDP to sw1 by address, SONMP to dev3."""
    return _raw(
        if_name=[_row("if_name", 1, OctetString("ge-0/0/1")), _row("if_name", 2, OctetString("ge-0/0/2"))],
        fdp_device_id=[_row("fdp_device_id", "1.1", OctetString("sw1"))],
        fdp_address=[_row("fdp_address", "1.1", IpAddress("10.60.0.1"))],
        fdp_port=[_row("fdp_port", "1.1", OctetString("Gi1/0/1"))],
        sonmp_ip=[_row("sonmp_ip", "1.2.10.60.0.3.1", IpAddress("10.60.0.3"))],
        arp=[_row("arp", "1.10.60.0.4", OctetString(hexValue="aabbcc000004"))],
    )


def test_parse_probe_reads_every_table():
    p = TD.parse_probe(switch1())
    by = {n["protocol"]: n for n in p["neighbors"]}
    assert by["lldp"] == {"protocol": "lldp", "ip": "10.60.0.2", "name": "sw2.corp",
                          "mac": "00:11:22:33:44:02", "local_port": "Gi1/0/1", "remote_port": "ge-0/0/1"}
    assert by["cdp"]["ip"] == "10.60.0.99" and by["cdp"]["local_port"] == "Gi1/0/5"
    assert "sonmp" not in by                      # slot 0 is the agent itself
    fdb = {e["mac"]: e for e in p["fdb"]}
    assert fdb["aa:bb:cc:00:00:04"] == {"mac": "aa:bb:cc:00:00:04", "vlan": 10, "if_index": 5,
                                        "port": "Gi1/0/5", "port_mac_count": 1, "ip": "10.60.0.4"}
    assert fdb["aa:bb:cc:00:01:00"]["port_mac_count"] == 10
    assert p["gateway"] == "10.60.0.254"
    assert {s["cidr"]: s["source"] for s in p["subnets"]} == {"10.60.0.0/24": "connected",
                                                             "172.16.0.0/16": "route"}
    assert p["own_macs"] == {"00:11:22:33:44:01"}


DEVICES = [{"id": i, "ip_address": f"10.60.0.{i}", "hostname": h}
           for i, h in ((1, "sw1"), (2, "sw2"), (3, "dev3"), (4, "dev4"), (5, "dev5"),
                        (9, "dev9"), (254, "gw"))]


def test_build_links_scores_and_prunes():
    probes = {1: TD.parse_probe(switch1()), 2: TD.parse_probe(switch2())}
    links = TD.build_links(probes, DEVICES)
    l12 = links[(1, 2)]
    assert l12["protocol"] == "lldp" and l12["confidence"] == 95
    assert l12["protocols"] == {"lldp", "fdp"}
    assert (l12["source_interface"], l12["target_interface"]) == ("Gi1/0/1", "ge-0/0/1")
    assert links[(1, 3)]["protocol"] == "cdp"                 # matched by name despite the serial
    assert links[(2, 3)]["protocol"] == "sonmp"
    l14 = links[(1, 4)]
    assert l14["protocol"] == "fdb" and l14["confidence"] == 70 and l14["source_interface"] == "Gi1/0/5"
    assert (2, 4) not in links                    # sw2's ARP entry for dev4 is pruned
    assert links[(1, 9)]["protocol"] == "arp"     # dev9 has no better attachment
    assert links[(1, 254)]["protocol"] == "gateway"
    assert links[(5, 254)]["protocol"] == "inferred"  # orphan joins the common gateway


def test_discovery_pass_upserts_ages_out_and_records_subnets_and_fdb(run, people):
    async def setup():
        async with AsyncSessionLocal() as db:
            await db.execute(text("DELETE FROM devices"))
            cred = Credential(name="p6-v2c", type="snmp_v2c",
                              community_string=encrypt_value("public"))
            db.add(cred)
            devs = {}
            for d in DEVICES:
                devs[d["id"]] = Device(ip_address=d["ip_address"], hostname=d["hostname"],
                                       status="up", snmp_status="on" if d["id"] in (1, 2) else "off")
                db.add(devs[d["id"]])
            await db.flush()
            for i in (1, 2):
                await db.execute(device_credentials.insert().values(
                    device_id=devs[i].id, credential_id=cred.id))
            ids = {k: v.id for k, v in devs.items()}
            stale = TopologyLink(source_device_id=ids[3], target_device_id=ids[9],
                                 link_type="discovered", protocol="arp", confidence=35,
                                 last_seen_at=datetime.now(timezone.utc) - timedelta(days=10))
            manual = TopologyLink(source_device_id=ids[3], target_device_id=ids[5], link_type="manual")
            db.add_all([stale, manual])
            await db.commit()
            return ids
    ids = run(setup())
    rev = {v: k for k, v in ids.items()}
    tables = {"10.60.0.1": switch1(), "10.60.0.2": switch2()}

    async def fake_probe(ip, auth):
        assert auth.community == "public"
        return tables[ip]

    r1 = run(TD.run_topology_discovery(probe=fake_probe))
    assert r1["status"] == "ok" and r1["devices_scanned"] == 2
    assert r1["aged_out"] == 1 and r1["by_protocol"]["lldp"] == 1 and r1["fdb_entries"] == 11

    async def state():
        async with AsyncSessionLocal() as db:
            links = {(rev[l.source_device_id], rev[l.target_device_id]): l for l in
                     (await db.execute(select(TopologyLink))).scalars()}
            subnets = {s.cidr: s.source for s in (await db.execute(select(Subnet))).scalars()}
            fdb = (await db.execute(select(MacForwardingEntry).where(
                MacForwardingEntry.mac == "aa:bb:cc:00:00:04"))).scalar_one()
            st = await db.get(TopologySettings, 1)
            return links, subnets, fdb, st
    links, subnets, fdb, st = run(state())
    assert links[(3, 5)].link_type == "manual"
    assert (3, 9) not in links
    assert links[(1, 2)].evidence["protocols"] == ["fdp", "lldp"]
    assert subnets == {"10.60.0.0/24": "connected", "172.16.0.0/16": "route"}
    assert fdb.ip_address == "10.60.0.4" and rev[fdb.matched_device_id] == 4
    assert st.last_result["links"] == r1["links"]
    first = links[(1, 2)].first_seen_at

    r2 = run(TD.run_topology_discovery(probe=fake_probe))
    assert r2["created"] == 0 and r2["updated"] == r1["links"]
    links, *_ = run(state())
    assert links[(1, 2)].first_seen_at == first and links[(1, 2)].last_seen_at > first

    # A second pass while one holds the lock is refused, not doubled.
    async def contended():
        async with AsyncSessionLocal() as s:
            await s.execute(text("SELECT pg_advisory_lock(:k)"), {"k": TD.RUN_LOCK})
            try:
                return await TD.run_topology_discovery(probe=fake_probe)
            finally:
                await s.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": TD.RUN_LOCK})
    assert run(contended())["status"] == "busy"


def test_real_agent_probe_yields_subnets_over_snmpv3(run, snmp_agent):
    raw = run(TD.probe_raw("127.0.0.1", SnmpAuth(**V3), port=snmp_agent))
    p = TD.parse_probe(raw)
    assert p["if_names"] and p["own_macs"]
    assert p["subnets"], "the agent's own interface subnets"


def test_topology_settings_subnets_mac_and_links_api(run, people):
    st, s = call(run, people.op, "GET", "/topology/settings")
    assert st == 200 and s["enabled"] is False and s["legend"][0]["protocol"] == "lldp"
    assert call(run, people.op, "PUT", "/topology/settings", {"enabled": True})[0] == 403
    st, err = call(run, people.admin, "PUT", "/topology/settings",
                   {"enabled": True, "interval_minutes": 30, "geo_tile_mode": "url",
                    "geo_tile_url": "https://tiles.example/{z}/{x}.png"})
    assert st == 422
    st, s = call(run, people.admin, "PUT", "/topology/settings",
                 {"enabled": True, "interval_minutes": 30, "age_out_hours": 24})
    assert st == 200 and s["interval_minutes"] == 30
    assert [a for a, _ in actions(run, "topology_settings")] == ["topology_settings.update"]

    import topology_worker
    assert run(topology_worker.due()) is True

    st, _ = call(run, people.admin, "POST", "/topology/subnets", {"cidr": "10.60.0.5/24", "name": "Lab"})
    assert st == 201
    assert call(run, people.admin, "POST", "/topology/subnets", {"cidr": "10.60.0.0/24"})[0] == 409
    st, body = call(run, people.op, "GET", "/topology/subnets")
    lab = body["subnets"][0]
    assert lab["cidr"] == "10.60.0.0/24" and lab["source"] == "manual" and lab["device_count"] == 4

    async def links_and_fdb():
        async with AsyncSessionLocal() as db:
            a, b = people.devs[:2]
            db.add_all([
                TopologyLink(source_device_id=a, target_device_id=b, link_type="discovered",
                             protocol="arp", confidence=35),
                TopologyLink(source_device_id=b, target_device_id=people.devs[2], link_type="manual"),
                MacForwardingEntry(device_id=a, mac="aa:bb:cc:dd:ee:ff", vlan=1, port="Gi1/0/7",
                                   ip_address="10.60.0.77", port_mac_count=1)])
            await db.commit()
    run(links_and_fdb())
    st, links = call(run, people.op, "GET", "/topology/links", params={"min_confidence": 50})
    assert [l["link_type"] for l in links] == ["manual"]
    st, hits = call(run, people.op, "GET", "/topology/mac", params={"q": "AABB.CCDD.EEFF"})
    assert st == 200 and hits[0]["port"] == "Gi1/0/7" and hits[0]["edge_port"] is True
    st, hits = call(run, people.op, "GET", "/topology/mac", params={"q": "10.60.0.77"})
    assert len(hits) == 1

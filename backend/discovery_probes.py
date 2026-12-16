"""Protocol and service detection for discovery (Task 6.1, RFP #4).

Each probe connects, speaks just enough of the protocol to recognise it,
and closes. Nothing logs in and nothing is written to the target.

    ssh      22          "SSH-" banner
    telnet   23          IAC negotiation or a login prompt
    smtp     25, 587     "220" greeting (EHLO for the capability list)
    pop3     110         "+OK" greeting;   pop3s 995 over TLS
    http     80, 8080    any HTTP response; https 443, 8443 over TLS
    rest     on http(s)  JSON from /api, /openapi.json, /swagger.json, /redfish/v1/
    soap     on http(s)  WSDL or a SOAP envelope from ?wsdl, /services, /ws
    wmi      135         DCE/RPC bind to the endpoint mapper is acknowledged
    winrm    5985, 5986  /wsman answers (401 Negotiate/Kerberos or 405)
    jmx      1099        Java RMI registry acknowledges JRMP
    ldap     389, 3268   rootDSE answers (naming context, DC functionality)
    ldaps    636         TLS + rootDSE
    kerberos 88          TCP listener (KDC)
    smb      445         TCP listener (used for the domain-controller role)
    snmpv3   161/udp     USM engine discovery answers (engine id, enterprise)

A host with LDAP and Kerberos, or a rootDSE that reports domain controller
functionality, gets the ``domain_controller`` role ("PDC/AD").

Concurrency is bounded twice: ``PROBE_CONCURRENCY`` connections in flight
across the whole run and ``HOST_CONCURRENCY`` hosts at once.
"""
import asyncio
import os
import re
import secrets
import ssl
import struct
import uuid
from datetime import datetime, timezone

PROBE_CONCURRENCY = max(1, int(os.environ.get("DISCOVERY_PROBE_CONCURRENCY", "64")))
HOST_CONCURRENCY = max(1, int(os.environ.get("DISCOVERY_PROBE_HOSTS", "16")))
CONNECT_TIMEOUT = float(os.environ.get("DISCOVERY_PROBE_TIMEOUT", "2.5"))
READ_TIMEOUT = 3.0

TCP_PORTS: list[tuple[str, int]] = [
    ("ssh", 22), ("telnet", 23), ("smtp", 25), ("smtp", 587),
    ("http", 80), ("http", 8080), ("https", 443), ("https", 8443),
    ("pop3", 110), ("pop3s", 995), ("wmi", 135),
    ("winrm", 5985), ("winrm", 5986), ("jmx", 1099),
    ("ldap", 389), ("ldap", 3268), ("ldaps", 636), ("kerberos", 88), ("smb", 445),
]
SERVICES = sorted({s for s, _ in TCP_PORTS} | {"rest", "soap", "snmpv3"})

# SNMPv3 engine ids carry the agent's IANA enterprise number.
ENTERPRISES = {
    9: "Cisco", 11: "HP", 43: "3Com", 45: "Nortel/Avaya", 311: "Microsoft", 674: "Dell",
    1916: "Extreme", 1991: "Brocade/Foundry", 2011: "Huawei", 2636: "Juniper",
    3375: "F5", 4526: "Netgear", 6486: "Alcatel-Lucent", 6876: "VMware", 8072: "Net-SNMP",
    12356: "Fortinet", 14823: "Aruba", 14988: "MikroTik", 25461: "Palo Alto",
    25506: "H3C", 30065: "Arista", 41112: "Ubiquiti",
}


# ── BER (just enough for LDAP and SNMPv3) ───────────────────────────────────

def _len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _len(len(content)) + content


def ber_int(n: int) -> bytes:
    b = n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big", signed=True)
    return tlv(0x02, b)


def ber_octets(b: bytes) -> bytes:
    return tlv(0x04, b)


def ber_seq(*parts: bytes) -> bytes:
    return tlv(0x30, b"".join(parts))


def ber_decode(data: bytes, pos: int = 0, end: int | None = None, depth: int = 0) -> list:
    """[(tag, value)] where constructed values are nested lists."""
    end = len(data) if end is None else end
    out = []
    while pos < end:
        if pos + 2 > end or depth > 12:
            raise ValueError("truncated")
        tag = data[pos]
        n = data[pos + 1]
        pos += 2
        if n & 0x80:
            k = n & 0x7F
            if k == 0 or k > 4 or pos + k > end:
                raise ValueError("bad length")
            n = int.from_bytes(data[pos:pos + k], "big")
            pos += k
        if pos + n > end:
            raise ValueError("truncated")
        body = data[pos:pos + n]
        if tag & 0x20:
            out.append((tag, ber_decode(data, pos, pos + n, depth + 1)))
        else:
            out.append((tag, body))
        pos += n
    return out


# ── SNMPv3 engine discovery ─────────────────────────────────────────────────

def snmpv3_discovery_packet(msg_id: int, req_id: int) -> bytes:
    usm = ber_seq(ber_octets(b""), ber_int(0), ber_int(0), ber_octets(b""),
                  ber_octets(b""), ber_octets(b""))
    pdu = tlv(0xA0, ber_int(req_id) + ber_int(0) + ber_int(0) + ber_seq())
    return ber_seq(
        ber_int(3),
        ber_seq(ber_int(msg_id), ber_int(65507), ber_octets(b"\x04"), ber_int(3)),
        ber_octets(usm),
        ber_seq(ber_octets(b""), ber_octets(b""), pdu),
    )


def parse_engine_report(data: bytes) -> dict | None:
    try:
        (tag, msg), = ber_decode(data)
        if tag != 0x30 or msg[0] != (0x02, b"\x03"):
            return None
        sec = msg[2][1]
        (_, usm), = ber_decode(sec)
        engine_id = usm[0][1]
        boots = int.from_bytes(usm[1][1], "big") if usm[1][1] else 0
        etime = int.from_bytes(usm[2][1], "big") if usm[2][1] else 0
    except (ValueError, IndexError, TypeError):
        return None
    if not engine_id:
        return None
    info = {"engine_id": engine_id.hex(), "engine_boots": boots, "engine_time": etime}
    if len(engine_id) >= 4 and engine_id[0] & 0x80:
        ent = int.from_bytes(engine_id[:4], "big") & 0x7FFFFFFF
        info["enterprise"] = ent
        if ent in ENTERPRISES:
            info["vendor"] = ENTERPRISES[ent]
    return info


async def probe_snmpv3(ip: str, port: int = 161, timeout: float = 2.0) -> dict | None:
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    class Proto(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            if not fut.done():
                fut.set_result(data)

        def error_received(self, exc):
            if not fut.done():
                fut.set_result(None)

    try:
        transport, _ = await loop.create_datagram_endpoint(Proto, remote_addr=(ip, port))
    except OSError:
        return None
    try:
        transport.sendto(snmpv3_discovery_packet(secrets.randbelow(2**30) + 1,
                                                 secrets.randbelow(2**30) + 1))
        data = await asyncio.wait_for(fut, timeout)
    except asyncio.TimeoutError:
        return None
    finally:
        transport.close()
    return parse_engine_report(data) if data else None


# ── TCP helpers ─────────────────────────────────────────────────────────────

def _tls() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def _open(ip, port, tls=False):
    return await asyncio.wait_for(
        asyncio.open_connection(ip, port, ssl=_tls() if tls else None,
                                server_hostname="" if tls else None),
        CONNECT_TIMEOUT)


async def _read(reader, n=1024, timeout=READ_TIMEOUT) -> bytes:
    try:
        return await asyncio.wait_for(reader.read(n), timeout)
    except (asyncio.TimeoutError, ConnectionError, OSError):
        return b""


def _close(writer):
    try:
        writer.close()
    except Exception:
        pass


def _clean(b: bytes, limit: int = 200) -> str:
    s = b.decode("utf-8", errors="replace")
    s = "".join(ch if ch.isprintable() else " " for ch in s)
    return re.sub(r"\s+", " ", s).strip()[:limit]


def _http_request(method: str, path: str, host: str, extra: str = "") -> bytes:
    return (f"{method} {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: nms-discovery\r\n"
            f"Accept: */*\r\nConnection: close\r\n{extra}\r\n").encode()


async def http_fetch(ip, port, tls, method, path, extra="", limit=4096) -> dict | None:
    try:
        reader, writer = await _open(ip, port, tls)
    except (OSError, asyncio.TimeoutError, ssl.SSLError):
        return None
    try:
        writer.write(_http_request(method, path, ip, extra))
        await writer.drain()
        buf = b""
        while len(buf) < limit:
            chunk = await _read(reader, limit - len(buf))
            if not chunk:
                break
            buf += chunk
    except (OSError, ssl.SSLError):
        return None
    finally:
        _close(writer)
    head, _, body = buf.partition(b"\r\n\r\n")
    lines = head.decode("latin-1", errors="replace").split("\r\n")
    m = re.match(r"HTTP/\d(?:\.\d)?\s+(\d{3})", lines[0] if lines else "")
    if not m:
        return None
    headers = {}
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        headers.setdefault(k.strip().lower(), v.strip())
    return {"status": int(m.group(1)), "headers": headers, "body": body}


# ── individual probes: return (banner, detail) or None ──────────────────────

async def _banner(ip, port, tls=False, send: bytes | None = None, n=512):
    try:
        reader, writer = await _open(ip, port, tls)
    except (OSError, asyncio.TimeoutError, ssl.SSLError):
        return None
    try:
        if send:
            writer.write(send)
            await writer.drain()
        return await _read(reader, n)
    finally:
        _close(writer)


async def p_ssh(ip, port):
    b = await _banner(ip, port)
    if b and b.startswith(b"SSH-"):
        return _clean(b.split(b"\n")[0]), {}
    return None


async def p_telnet(ip, port):
    b = await _banner(ip, port)
    if b is None:
        return None
    if b[:1] == b"\xff" or re.search(rb"(login|username|password)\s*:", b, re.I):
        text = bytes(x for x in b if x < 0xF0 and (x >= 32 or x in (10, 13)))
        return _clean(text) or "telnet", {}
    return None


async def p_smtp(ip, port):
    try:
        reader, writer = await _open(ip, port)
    except (OSError, asyncio.TimeoutError):
        return None
    try:
        greet = await _read(reader)
        if not greet.startswith(b"220"):
            return None
        writer.write(b"EHLO nms-discovery\r\n")
        await writer.drain()
        ehlo = await _read(reader)
        writer.write(b"QUIT\r\n")
        caps = [ln[4:].strip() for ln in ehlo.decode("latin-1").split("\r\n")
                if ln[:3] == "250" and len(ln) > 4]
        return _clean(greet), {"ehlo": caps[1:21]}
    except OSError:
        return None
    finally:
        _close(writer)


async def p_pop3(ip, port, tls=False):
    b = await _banner(ip, port, tls)
    if b and b.startswith(b"+OK"):
        return _clean(b), {"tls": tls}
    return None


async def p_http(ip, port, tls=False):
    r = await http_fetch(ip, port, tls, "GET", "/")
    if r is None:
        return None
    title = re.search(rb"<title[^>]*>(.*?)</title>", r["body"], re.I | re.S)
    detail = {"status": r["status"], "server": r["headers"].get("server"), "tls": tls}
    if title:
        detail["title"] = _clean(title.group(1), 120)
    return (r["headers"].get("server") or f"HTTP {r['status']}")[:200], detail


REST_PATHS = ("/api", "/api/v1", "/openapi.json", "/swagger.json", "/redfish/v1/", "/restconf/data")
SOAP_PATHS = ("/?wsdl", "/services", "/ws", "/soap")


async def p_rest_soap(ip, port, tls) -> list[tuple[str, int, str, dict]]:
    found = []
    for path in REST_PATHS:
        r = await http_fetch(ip, port, tls, "GET", path, limit=2048)
        if r and r["status"] in (200, 401, 403) and "json" in r["headers"].get("content-type", ""):
            found.append(("rest", port, f"REST {path}", {"path": path, "status": r["status"],
                                                         "tls": tls}))
            break
    for path in SOAP_PATHS:
        r = await http_fetch(ip, port, tls, "GET", path, limit=4096)
        if not r:
            continue
        ct = r["headers"].get("content-type", "")
        body = r["body"][:4096].lower()
        if ("xml" in ct or b"<?xml" in body) and (b"wsdl" in body or b"soap" in body
                                                  or b"envelope" in body):
            found.append(("soap", port, f"SOAP {path}", {"path": path, "status": r["status"],
                                                         "tls": tls}))
            break
    return found


_EPM = uuid.UUID("e1af8308-5d1f-11c9-91a4-08002b14a0fa").bytes_le
_NDR = uuid.UUID("8a885d04-1ceb-11c9-9fe8-08002b104860").bytes_le


def rpc_bind_packet() -> bytes:
    body = struct.pack("<HHI", 5840, 5840, 0) + struct.pack("<B3x", 1)
    body += struct.pack("<HBx", 0, 1) + _EPM + struct.pack("<HH", 3, 0) + _NDR + struct.pack("<I", 2)
    header = struct.pack("<BBBB4sHHI", 5, 0, 11, 3, b"\x10\x00\x00\x00", 16 + len(body), 0, 1)
    return header + body


async def p_wmi(ip, port):
    b = await _banner(ip, port, send=rpc_bind_packet(), n=256)
    if b and len(b) >= 3 and b[0] == 5 and b[2] == 12:
        return "MSRPC endpoint mapper", {"rpc": "bind_ack"}
    return None


async def p_winrm(ip, port):
    tls = port == 5986
    r = await http_fetch(ip, port, tls, "POST", "/wsman",
                         extra="Content-Type: application/soap+xml;charset=UTF-8\r\n"
                               "Content-Length: 0\r\n")
    if not r:
        return None
    auth = r["headers"].get("www-authenticate", "")
    if r["status"] in (401, 405, 415, 500) or "negotiate" in auth.lower():
        return f"WinRM ({auth.split(' ')[0] or r['status']})"[:200], {
            "status": r["status"], "auth": auth[:80], "tls": tls}
    return None


async def p_jmx(ip, port):
    b = await _banner(ip, port, send=b"JRMI\x00\x02\x4b", n=128)
    if b and b[:1] == b"\x4e":
        return "Java RMI registry", {"rmi": "protocol_ack"}
    return None


def ldap_rootdse_request() -> bytes:
    attrs = ber_seq(*[ber_octets(a.encode()) for a in (
        "defaultNamingContext", "dnsHostName", "domainControllerFunctionality",
        "isGlobalCatalogReady", "supportedLDAPVersion", "vendorName", "ldapServiceName")])
    search = tlv(0x63, ber_octets(b"") + tlv(0x0A, b"\x00") + tlv(0x0A, b"\x00")
                 + ber_int(0) + ber_int(5) + tlv(0x01, b"\x00")
                 + tlv(0x87, b"objectClass") + attrs)
    return ber_seq(ber_int(1), search)


def _span(data: bytes, pos: int) -> int:
    """End offset of the TLV starting at ``pos``."""
    n = data[pos + 1]
    if n & 0x80:
        k = n & 0x7F
        return pos + 2 + k + int.from_bytes(data[pos + 2:pos + 2 + k], "big")
    return pos + 2 + n


def parse_ldap_attrs(data: bytes) -> dict | None:
    """Attributes of the first SearchResultEntry in a run of LDAP messages."""
    out: dict = {}
    pos = 0
    try:
        while pos + 2 <= len(data):
            end = _span(data, pos)
            if end > len(data):
                break
            (_, msg), = ber_decode(data[pos:end])
            pos = end
            op_tag, op = msg[1]
            if op_tag == 0x64:            # SearchResultEntry
                for _, attr in op[1][1]:
                    name = attr[0][1].decode("utf-8", "replace")
                    vals = [v.decode("utf-8", "replace") for _, v in attr[1][1]]
                    out[name] = vals[0] if len(vals) == 1 else vals
            elif op_tag == 0x65:          # SearchResultDone
                break
    except (ValueError, IndexError, TypeError):
        pass
    return out or None


async def p_ldap(ip, port, tls=False):
    try:
        reader, writer = await _open(ip, port, tls)
    except (OSError, asyncio.TimeoutError, ssl.SSLError):
        return None
    try:
        writer.write(ldap_rootdse_request())
        await writer.drain()
        buf = b""
        for _ in range(8):
            chunk = await _read(reader, 8192)
            if not chunk:
                break
            buf += chunk
            if b"\x65" in buf[-64:] or len(buf) > 32768:
                break
    except (OSError, ssl.SSLError):
        return None
    finally:
        _close(writer)
    if not buf or buf[0] != 0x30:
        return None
    attrs = parse_ldap_attrs(buf) or {}
    detail = {"tls": tls, **{k: v for k, v in attrs.items() if isinstance(v, (str, list))}}
    if port == 3268:
        detail["global_catalog"] = True
    label = attrs.get("dnsHostName") or attrs.get("defaultNamingContext") or "LDAP"
    return str(label)[:200], detail


async def p_open(ip, port):
    try:
        _, writer = await _open(ip, port)
    except (OSError, asyncio.TimeoutError):
        return None
    _close(writer)
    return None, {}


PROBE_FUNCS = {
    "ssh": p_ssh, "telnet": p_telnet, "smtp": p_smtp,
    "pop3": p_pop3, "pop3s": lambda ip, port: p_pop3(ip, port, True),
    "http": p_http, "https": lambda ip, port: p_http(ip, port, True),
    "wmi": p_wmi, "winrm": p_winrm, "jmx": p_jmx,
    "ldap": p_ldap, "ldaps": lambda ip, port: p_ldap(ip, port, True),
    "kerberos": p_open, "smb": p_open,
}


def roles_for(services: list[dict]) -> list[str]:
    names = {s["service"] for s in services}
    roles = []
    dc = any(s["service"] in ("ldap", "ldaps") and s["detail"].get("domainControllerFunctionality")
             for s in services)
    if dc or ({"kerberos"} <= names and names & {"ldap", "ldaps"}):
        roles.append("domain_controller")
    if names & {"wmi", "winrm"}:
        roles.append("windows_management")
    if "jmx" in names:
        roles.append("java_application")
    if names & {"smtp", "pop3", "pop3s"}:
        roles.append("mail")
    if names & {"rest", "soap"}:
        roles.append("web_service")
    return roles


async def probe_host(ip: str, *, ports: list[tuple[str, int]] | None = None,
                     snmpv3: bool = True, web_services: bool = True,
                     sem: asyncio.Semaphore | None = None) -> dict:
    """Everything found on one host: {"ip", "services": [...], "roles": [...]}."""
    sem = sem or asyncio.Semaphore(PROBE_CONCURRENCY)
    ports = ports if ports is not None else TCP_PORTS

    async def one(service, port):
        async with sem:
            try:
                r = await PROBE_FUNCS[service](ip, port)
            except Exception:
                return None
        if r is None:
            return None
        banner, detail = r
        return {"service": service, "port": port, "transport": "tcp",
                "banner": banner, "detail": detail or {}}

    tasks = [one(s, p) for s, p in ports if s in PROBE_FUNCS]

    async def v3():
        async with sem:
            info = await probe_snmpv3(ip)
        if info:
            return {"service": "snmpv3", "port": 161, "transport": "udp",
                    "banner": f"engine {info['engine_id'][:24]}"
                              + (f" ({info['vendor']})" if info.get("vendor") else ""),
                    "detail": info}
        return None

    if snmpv3:
        tasks.append(v3())
    found = [r for r in await asyncio.gather(*tasks) if r]
    if web_services:
        extra = []
        for s in [x for x in found if x["service"] in ("http", "https")]:
            async with sem:
                try:
                    extra += await p_rest_soap(ip, s["port"], s["service"] == "https")
                except Exception:
                    pass
        for svc, port, banner, detail in extra:
            found.append({"service": svc, "port": port, "transport": "tcp",
                          "banner": banner, "detail": detail})
    found.sort(key=lambda s: (s["port"], s["service"]))
    return {"ip": ip, "services": found, "roles": roles_for(found)}


async def probe_hosts(ips: list[str], **kw) -> dict[str, dict]:
    sem = asyncio.Semaphore(PROBE_CONCURRENCY)
    host_sem = asyncio.Semaphore(HOST_CONCURRENCY)

    async def run(ip):
        async with host_sem:
            return await probe_host(ip, sem=sem, **kw)

    results = await asyncio.gather(*[run(ip) for ip in ips], return_exceptions=True)
    return {ip: r for ip, r in zip(ips, results) if isinstance(r, dict)}


async def save_services(session, device_id: int, result: dict) -> int:
    """Upsert what was found; drop services this host no longer offers."""
    from sqlalchemy import delete, select
    from app.models.discovery import DeviceService

    now = datetime.now(timezone.utc)
    existing = {(s.service, s.port): s for s in (await session.execute(
        select(DeviceService).where(DeviceService.device_id == device_id))).scalars()}
    seen = set()
    for s in result["services"]:
        key = (s["service"], s["port"])
        seen.add(key)
        row = existing.get(key)
        detail = {**s["detail"]}
        if s["service"] in ("ldap", "ldaps") and "domain_controller" in result["roles"]:
            detail["role"] = "domain_controller"
        if row is None:
            session.add(DeviceService(device_id=device_id, service=s["service"], port=s["port"],
                                      transport=s["transport"], banner=(s["banner"] or None),
                                      detail=detail, first_seen_at=now, last_seen_at=now))
        else:
            row.banner = s["banner"] or row.banner
            row.detail = detail
            row.last_seen_at = now
    gone = [row.id for key, row in existing.items() if key not in seen]
    if gone:
        await session.execute(delete(DeviceService).where(DeviceService.id.in_(gone)))
    return len(seen)


if __name__ == "__main__":
    import json
    import sys
    print(json.dumps(asyncio.run(probe_host(sys.argv[1])), indent=2, default=str))

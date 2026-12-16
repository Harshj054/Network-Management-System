"""
Standalone async network discovery engine.

Can be run directly:
    python discovery_worker.py 192.168.1.0/24

Or imported and called from FastAPI via `run_scan()`.

Architecture:
  1. Parse the CIDR subnet into individual host IPs.
  2. Fan out concurrent ICMP ping probes (asyncio subprocess calling system ping).
  3. For every host that responds, attempt SNMP GET on sysDescr / sysName
     using credential profiles loaded from the database.
  4. Parse sysDescr to extract vendor and model.
  5. Upsert each discovered device into the database.
  6. Return a list of per-IP results for the API/UI to consume.
"""

import asyncio
import ipaddress
import os
import re
import sys
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import select, text

from app import audit

# Re-use the app's DB machinery
from app.core.membership import expand_scan_targets
from app.core.database import AsyncSessionLocal
from app.core.security import decrypt_value
from app.models.device import Device
from app.models.credential import Credential
from app.models.installed_software import InstalledSoftware
from app.models.subnet_group import SubnetGroupEntry

# Keep in sync with ENTRY_WRITE_LOCK in app/api/routes/subnet_groups.py: a
# scan that pins devices must not race a group edit over the same entries.
ENTRY_WRITE_LOCK = 7_204_115

# Hosts probed at once. A dead address costs about a second of ping timeout,
# so a full /16 takes roughly 65,536 / this many seconds.
SCAN_CONCURRENCY = max(1, int(os.environ.get("DISCOVERY_CONCURRENCY", "128")))
# Existing addresses are looked up this many at a time when saving results.
_LOOKUP_CHUNK = 5000


# ---------------------------------------------------------------------------
# 1. ICMP ping via subprocess (no raw-socket privilege required)
# ---------------------------------------------------------------------------

async def ping_host(ip: str, timeout: int = 1) -> tuple[bool, int | None]:
    """Returns (alive, ttl). TTL is parsed from ping stdout when available."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "ping", "-c", "1", "-W", str(timeout), str(ip),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout + 2)
        if proc.returncode != 0:
            return False, None
        # Parse "ttl=<N>" from ping output (Linux format)
        ttl = None
        m = re.search(r'ttl=(\d+)', stdout.decode("utf-8", errors="replace"), re.IGNORECASE)
        if m:
            ttl = int(m.group(1))
        return True, ttl
    except (asyncio.TimeoutError, OSError):
        return False, None


def guess_os_from_ttl(ttl: int) -> str | None:
    """
    Infer OS family from ICMP reply TTL.
    TTL decrements per hop, so we find the nearest standard initial value.
    Standard initial TTLs: 255 (network gear), 128 (Windows), 64 (Linux/macOS), 254 (Solaris).
    """
    if ttl <= 0:
        return None
    # Find which standard initial TTL this response most likely came from
    # by picking the smallest initial TTL that is >= the observed TTL
    candidates = [
        (64,  "Linux / macOS"),
        (128, "Windows"),
        (254, "Solaris / HP-UX"),
        (255, "Network Device (Cisco/Juniper)"),
    ]
    for initial, label in candidates:
        if ttl <= initial:
            hops = initial - ttl
            # Reject if hops seem unreasonably large (bad TTL bucket guess)
            if hops <= 30:
                return f"{label} (TTL {ttl}, ~{hops} hop{'s' if hops != 1 else ''})"
    return None


# ---------------------------------------------------------------------------
# 2. SNMP fingerprinting
# ---------------------------------------------------------------------------

OID_SYS_DESCR = "1.3.6.1.2.1.1.1.0"
OID_SYS_NAME = "1.3.6.1.2.1.1.5.0"
OID_SYS_LOCATION = "1.3.6.1.2.1.1.6.0"
OID_HR_SW_INSTALLED = "1.3.6.1.2.1.25.6.3.1.2"


async def snmp_get(ip: str, community: str, oid: str, timeout: int = 2) -> str | None:
    """SNMP v2c GET using aiosnmp."""
    try:
        import aiosnmp
        async with aiosnmp.Snmp(host=ip, community=community, port=161, timeout=timeout, retries=1) as snmp:
            result = await snmp.get(oid)
            if result and result[0].value is not None:
                val = result[0].value
                return val.decode() if isinstance(val, bytes) else str(val)
    except Exception:
        return None
    return None


async def snmp_walk(ip: str, community: str, oid: str, timeout: int = 5) -> list[str]:
    """Walk a subtree, GETBULK first.

    The one caller is the installed-package list, which runs to 853 rows on a
    stock Ubuntu server. One GETNEXT round trip per row never finished inside
    the timeout, so this returned [] and the device looked like it had no
    software inventory. SNMPv1 has no GETBULK, hence the fallback.
    """
    try:
        import aiosnmp
        async with aiosnmp.Snmp(host=ip, community=community, port=161, timeout=timeout, retries=1) as snmp:
            try:
                results = await snmp.bulk_walk(oid)
            except Exception:
                results = await snmp.walk(oid)
            out = []
            for r in results:
                val = r.value
                if val is not None:
                    out.append(val.decode("utf-8", errors="replace") if isinstance(val, bytes) else str(val))
            return out
    except Exception:
        return []


async def snmp_fingerprint(ip: str, community) -> dict:
    """sysDescr/sysName/sysLocation. ``community`` is a v2c string or an
    SnmpAuth (Task 6.1: SNMPv3 credentials go through pysnmp's USM)."""
    from app.snmp.auth import SnmpAuth, as_str, get as v3_get
    if isinstance(community, SnmpAuth) and community.version == "3":
        got = await v3_get(ip, community, [OID_SYS_DESCR, OID_SYS_NAME, OID_SYS_LOCATION])
        sys_descr, sys_name, sys_location = (as_str(got[o]) for o in
                                             (OID_SYS_DESCR, OID_SYS_NAME, OID_SYS_LOCATION))
    else:
        if isinstance(community, SnmpAuth):
            community = community.community
        sys_descr, sys_name, sys_location = await asyncio.gather(
            snmp_get(ip, community, OID_SYS_DESCR),
            snmp_get(ip, community, OID_SYS_NAME),
            snmp_get(ip, community, OID_SYS_LOCATION),
        )
    vendor, model = parse_sys_descr(sys_descr or "")
    return {
        "hostname": sys_name,
        "vendor": vendor,
        "model": model,
        "location": sys_location,
        "sys_descr": sys_descr,
        "os_info": parse_os_info(sys_descr),
    }


# ---------------------------------------------------------------------------
# 3. sysDescr parser — vendor / model extraction
# ---------------------------------------------------------------------------

VENDOR_PATTERNS = [
    (r"[Cc]isco",    "Cisco"),
    (r"[Jj]uniper",  "Juniper"),
    (r"[Aa]rista",   "Arista"),
    (r"[Hh]uawei",   "Huawei"),
    (r"[Ll]inux",    "Linux"),
    (r"[Mm]ikro[Tt]ik", "MikroTik"),
    (r"[Ff]ortinet|[Ff]orti[Gg]ate", "Fortinet"),
    (r"[Pp]alo [Aa]lto|PAN-OS", "Palo Alto"),
    (r"[Ww]indows|[Mm]icrosoft", "Microsoft"),
    (r"\bHP\b|[Hh]ewlett[- ][Pp]ackard|[Pp]ro[Cc]urve|[Aa]ruba", "HP"),
    (r"[Dd]ell|[Pp]ower[Cc]onnect|[Ff]orce10", "Dell"),
    (r"[Nn]etgear", "Netgear"),
    (r"[Uu]biquiti|[Ee]dge[Ss]witch|[Uu]ni[Ff]i", "Ubiquiti"),
    (r"[Ss]onic[Ww]all", "SonicWall"),
    (r"[Vv][Mm]ware|ESXi", "VMware"),
    (r"[Ss]ynology", "Synology"),
    (r"[Bb]rocade|[Ff]oundry", "Brocade"),
    (r"[Zz]yxel", "Zyxel"),
    (r"[Tt][Pp]-[Ll]ink", "TP-Link"),
    (r"[Xx]erox", "Xerox"),
    (r"[Cc]anon", "Canon"),
    (r"[Ee]pson", "Epson"),
    (r"[Bb]rother", "Brother"),
    (r"[Kk]yocera", "Kyocera"),
    (r"[Ll]exmark", "Lexmark"),
    (r"[Rr]icoh", "Ricoh"),
    (r"[Ss]iemens|SIMATIC|SCALANCE", "Siemens"),
    (r"[Rr]ockwell|[Aa]llen-?[Bb]radley", "Rockwell"),
    (r"[Ss]chneider|[Mm]odicon", "Schneider"),
    (r"[Mm]oxa", "Moxa"),
]

MODEL_PATTERNS = [
    (r"PID:\s*([^,]+)",           r"\1"),         # HP/Cisco product-id field
    (r"MODEL:\s*([^,]+)",         r"\1"),         # some printer/UPS agents
    (r"(S7-\d+\S*)",              r"\1"),         # Siemens SIMATIC PLC
    (r"(SCALANCE\s+\S+)",         r"\1"),         # Siemens industrial switch
    (r"C(\d{4}[A-Z]*)",          r"C\1"),       # Cisco Catalyst
    (r"(WS-C\S+)",               r"\1"),         # Cisco WS- models
    (r"(ASR\S+)",                 r"\1"),         # Cisco ASR
    (r"(ISR\S+)",                 r"\1"),         # Cisco ISR
    (r"(MX\d+)",                  r"\1"),         # Juniper MX
    (r"(EX\d+)",                  r"\1"),         # Juniper EX
    (r"(SRX\d+)",                 r"\1"),         # Juniper SRX
    (r"(DCS-\S+)",                r"\1"),         # Arista
    (r"([A-Z]{2,3}-\d{3,5}\S*)",  r"\1"),         # Generic model codes
]


def parse_os_info(descr: str) -> str | None:
    """Extract a short human-readable OS string from sysDescr."""
    if not descr:
        return None
    d = descr.strip()

    m = re.search(r'Linux[^\s]*\s+[^\s]+\s+(\S+)', d)
    if m:
        ver = m.group(1).split('-')[0]
        distro = next((n for n in ('Ubuntu', 'Debian', 'CentOS', 'Red Hat', 'Fedora', 'Alpine') if n.lower() in d.lower()), None)
        return f"Linux {ver}" + (f" ({distro})" if distro else "")

    # "Cisco IOS Software, C2960 Software (C2960-LANBASEK9-M), Version 15.0(2)SE11"
    # puts the image name between "Software" and "Version", so the version has to
    # be searched for rather than assumed to sit in the next comma field.
    m = re.search(r'Cisco IOS[^,]*Software.*?Version\s+([^\s,]+)', d)
    if m:
        return f"IOS {m.group(1).rstrip(',')}"

    m = re.search(r'(IOS-XE|NX-OS)\s+Software.*?Version\s+(\S+)', d)
    if m:
        return f"{m.group(1)} {m.group(2).rstrip(',')}"

    m = re.search(r'JUNOS\s+(\S+)', d, re.IGNORECASE)
    if m:
        return f"JunOS {m.group(1).rstrip(',')}"

    m = re.search(r'Arista.*?EOS\s+version\s+(\S+)', d, re.IGNORECASE)
    if m:
        return f"EOS {m.group(1)}"

    # Two shapes in the wild: the Microsoft SNMP agent's
    # "Software: Windows Version 6.0 (Build 6001 Multiprocessor Free)" and the
    # newer "Windows <hostname> <major.minor.build> [Server] ...". Both yield
    # (NT version, build), so they share the mapping below.
    m = (re.search(r'Windows\s+Version\s+(\d+\.\d+)\s*\(Build\s+(\d+)', d)
         or re.search(r'Windows\s+\S+\s+(\d+\.\d+)\.(\d+)', d))
    if m:
        nt, build = m.group(1), int(m.group(2))
        is_server = 'Server' in d
        # Windows 10/11 still report NT 6.3 to legacy interfaces, the SNMP
        # service included, so a 6.3 with a build far past 8.1's 9600 is really
        # a modern release and only the build number can tell them apart.
        if nt == '6.3' and build > 9600:
            nt = '10.0'
        _win_map = {
            '5.0': 'Windows 2000',
            '5.1': 'Windows XP',
            '5.2': 'Windows Server 2003',
            '6.0': ('Windows Server 2008',    'Windows Vista'),
            '6.1': ('Windows Server 2008 R2', 'Windows 7'),
            '6.2': ('Windows Server 2012',    'Windows 8'),
            '6.3': ('Windows Server 2012 R2', 'Windows 8.1'),
            '10.0': ('Windows Server 2016+',  'Windows 10/11'),
        }
        label = _win_map.get(nt)
        if isinstance(label, tuple):
            label = label[0] if is_server else label[1]
        if nt == '10.0':
            if is_server:
                if build >= 26100:   label = 'Windows Server 2025'
                elif build >= 20348: label = 'Windows Server 2022'
                elif build >= 17763: label = 'Windows Server 2019'
                else:                label = 'Windows Server 2016'
            else:
                label = 'Windows 11' if build >= 22000 else 'Windows 10'
        if label:
            return f"{label} (build {build})"
        return f"Windows NT {nt} build {build}"
    # Standard "Windows Server 2019" or "Windows 10" format
    m = re.search(r'Windows\s+(Server\s+)?(\d{4}[^\s,]*)', d)
    if m:
        return f"Windows {(m.group(1) or '') + m.group(2)}".strip()

    m = re.search(r'FortiGate.*?v(\d[\d.]+)', d, re.IGNORECASE)
    if m:
        return f"FortiOS {m.group(1)}"

    m = re.search(r'RouterOS\s+(\S+)', d, re.IGNORECASE)
    if m:
        return f"RouterOS {m.group(1)}"

    # Nothing recognised — printers, PLCs and appliances have no OS string at
    # all. A short sysDescr is worth showing whole ("Siemens, SIMATIC, S7-300");
    # a long one is an inventory dump, so take its first comma field rather than
    # truncating mid-word into "...,FN:XV3N4KP,SVCID".
    d = d.strip()
    if len(d) <= 60:
        return d or None
    return d.split(',')[0].strip()[:60] or None


def parse_sys_descr(descr: str) -> tuple[str | None, str | None]:
    vendor = None
    for pattern, name in VENDOR_PATTERNS:
        if re.search(pattern, descr):
            vendor = name
            break

    model = None
    for pattern, repl in MODEL_PATTERNS:
        m = re.search(pattern, descr)
        if m:
            model = m.expand(repl)
            break

    return vendor, model


# ---------------------------------------------------------------------------
# 4. DB upsert — insert or update discovered device
# ---------------------------------------------------------------------------

async def upsert_unknown_device(session, ip: str):
    """Store a non-responding IP as status=unknown only if it doesn't exist yet."""
    result = await session.execute(select(Device).where(Device.ip_address == ip))
    if result.scalar_one_or_none() is None:
        now = datetime.now(timezone.utc)
        session.add(Device(ip_address=ip, status="unknown", created_at=now, updated_at=now))


async def upsert_device(session, ip: str, info: dict, credential_id: int | None):
    result = await session.execute(select(Device).where(Device.ip_address == ip))
    device = result.scalar_one_or_none()
    now = datetime.now(timezone.utc)

    if device is None:
        device = Device(
            ip_address=ip,
            hostname=info.get("hostname"),
            vendor=info.get("vendor"),
            model=info.get("model"),
            location=info.get("location"),
            os_info=info.get("os_info"),
            status="up",
            created_at=now,
            updated_at=now,
        )
        session.add(device)
    else:
        if info.get("hostname"):
            device.hostname = info["hostname"]
        if info.get("vendor"):
            device.vendor = info["vendor"]
        if info.get("model"):
            device.model = info["model"]
        if info.get("location"):
            device.location = info["location"]
        if info.get("os_info"):
            device.os_info = info["os_info"]
        device.status = "up"
        device.updated_at = now

    await session.flush()

    if credential_id:
        from app.models.device_credential import device_credentials
        existing = await session.execute(
            select(device_credentials).where(
                device_credentials.c.device_id == device.id,
                device_credentials.c.credential_id == credential_id,
            )
        )
        if existing.first() is None:
            await session.execute(
                device_credentials.insert().values(
                    device_id=device.id,
                    credential_id=credential_id,
                )
            )

    return device


async def _pin_devices_to_group(session, addresses: list[str], group_id: int) -> tuple[int, int]:
    """Pin every scanned address into group_id, moving it from any other group.

    Returns (added, moved). Group membership stays derived from entries; a
    pinned device entry is how an exact discovered IP joins a group.
    """
    await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": ENTRY_WRITE_LOCK})

    device_ids: set[int] = set()
    unique = list(dict.fromkeys(addresses))
    for start in range(0, len(unique), _LOOKUP_CHUNK):
        rows = await session.execute(
            select(Device.id).where(Device.ip_address.in_(unique[start:start + _LOOKUP_CHUNK]))
        )
        device_ids.update(rows.scalars())
    if not device_ids:
        return 0, 0

    ids = list(device_ids)
    existing: dict[int, SubnetGroupEntry] = {}
    for start in range(0, len(ids), _LOOKUP_CHUNK):
        rows = await session.execute(
            select(SubnetGroupEntry).where(
                SubnetGroupEntry.kind == "device",
                SubnetGroupEntry.device_id.in_(ids[start:start + _LOOKUP_CHUNK]),
            )
        )
        for entry in rows.scalars():
            existing[entry.device_id] = entry

    added = moved = 0
    for device_id in ids:
        entry = existing.get(device_id)
        if entry is None:
            session.add(SubnetGroupEntry(group_id=group_id, kind="device", device_id=device_id))
            added += 1
        elif entry.group_id != group_id:
            entry.group_id = group_id
            moved += 1
    return added, moved


# ---------------------------------------------------------------------------
# 5. Main scan orchestrator
# ---------------------------------------------------------------------------

async def scan_host(ip: str, communities: list[tuple[int, str]], credential_id: int | None):
    """Scan a single host: ping (capturing TTL), then SNMP fingerprint if alive."""
    alive, ttl = await ping_host(ip)
    if not alive:
        return {"ip": ip, "status": "down", "detail": "No ping response"}

    ttl_os_hint = guess_os_from_ttl(ttl) if ttl is not None else None

    info = {"hostname": None, "vendor": None, "model": None, "os_info": None}

    snmp_version = None
    for cred_id, community in communities:
        result = await snmp_fingerprint(ip, community)
        if result.get("hostname") or result.get("vendor"):
            info = result
            credential_id = cred_id
            snmp_version = getattr(community, "label", "v2c")
            break

    # SNMP sysDescr takes priority; TTL hint fills in when SNMP gives nothing
    os_info = info.get("os_info") or ttl_os_hint

    detail = f"Discovered: {info.get('vendor') or 'Unknown'} {info.get('model') or ''}".strip()
    if snmp_version and snmp_version != "v2c":
        detail += " · SNMPv3"
    if ttl_os_hint and not info.get("os_info"):
        detail += f" · TTL={ttl}"

    return {
        "ip": ip,
        "status": "up",
        "hostname": info.get("hostname"),
        "vendor": info.get("vendor"),
        "model": info.get("model"),
        "os_info": os_info,
        "detail": detail,
        "_credential_id": credential_id,
    }


async def run_scan(
    subnet: str,
    credential_id: int | None = None,
    on_result: Callable[[dict], None] | None = None,
    stop: asyncio.Event | None = None,
    on_saving: Callable[[], None] | None = None,
    group_id: int | None = None,
    on_grouped: Callable[[dict], None] | None = None,
    detect_services: bool = False,
    on_probing: Callable[[int], None] | None = None,
    csv_rows: list[dict] | None = None,
    on_csv_applied: Callable[[dict], None] | None = None,
) -> list[dict]:
    """
    Main entry point. Scans every address in the target concurrently.

    Algorithm:
      1. Load SNMP community strings from the credentials table.
         If a specific credential_id is given, prioritize it.
      2. Expand the subnets, ranges and addresses into host addresses.
      3. Fan out SCAN_CONCURRENCY workers that ping+SNMP one host each.
         `on_result` is told about every finished host, for progress.
         Setting `stop` makes the workers finish the host in hand and quit.
       4. Upsert what was scanned into the DB; when group_id is given, pin every
          address (responding or not) into that group.
       5. Return the result list, in address order.
    """
    # Load SNMP credentials: v2c communities and, since Task 6.1, v3 USM users.
    from app.snmp.auth import SnmpAuth
    communities: list[tuple[int, SnmpAuth]] = []
    async with AsyncSessionLocal() as session:
        query = select(Credential).where(Credential.type.in_(["snmp_v2c", "snmp_v3"]))
        result = await session.execute(query)
        creds = result.scalars().all()
        if credential_id:
            creds = sorted(creds, key=lambda c: c.id != credential_id)
        for c in creds:
            auth = SnmpAuth.from_credential(c, decrypt_value)
            if auth is not None:
                communities.append((c.id, auth))

    # Subnets, ranges and single addresses, capped to avoid accidental massive scans
    try:
        hosts = expand_scan_targets(subnet)
    except ValueError as e:
        return [{"ip": subnet[:64], "status": "error", "detail": str(e)}]

    if not hosts:
        return [{"ip": subnet[:64], "status": "error", "detail": "No hosts in range"}]

    # A fixed pool pulling from a shared index, rather than one task per
    # address: a /16 is 65,536 addresses, and a stop has to take effect
    # without cancelling every queued coroutine.
    slots: list[dict | None] = [None] * len(hosts)
    next_index = 0

    async def worker():
        nonlocal next_index
        while not (stop and stop.is_set()):
            i = next_index
            if i >= len(hosts):
                return
            next_index += 1
            try:
                r = await scan_host(hosts[i], communities, credential_id)
            except Exception as exc:  # one bad host must not end the scan
                r = {"ip": hosts[i], "status": "error", "detail": str(exc)[:200]}
            slots[i] = r
            if on_result:
                on_result(r)

    await asyncio.gather(*[worker() for _ in range(min(SCAN_CONCURRENCY, len(hosts)))])
    results = [r for r in slots if r is not None]
    if on_saving:
        on_saving()

    # Installed software via hrSWInstalledName walks, for every live host at
    # once rather than one after another: a walk that gets no answer costs
    # its full timeout, and a large range can have hundreds of live hosts.
    walk_sem = asyncio.Semaphore(SCAN_CONCURRENCY)

    async def software_of(r: dict) -> list[str]:
        cred_id = r.get("_credential_id")
        auth = next((c for cid, c in communities if cid == cred_id),
                    communities[0][1] if communities else SnmpAuth(version="2c", community="public"))
        async with walk_sem:
            try:
                if auth.version == "3":
                    from app.snmp.auth import as_str, walk as v3_walk
                    rows = await v3_walk(r["ip"], auth, OID_HR_SW_INSTALLED, deadline=20)
                    return [v for v in (as_str(val) for _, val in rows) if v]
                return await snmp_walk(r["ip"], auth.community, OID_HR_SW_INSTALLED)
            except Exception:
                return []

    live = [r for r in results if r["status"] == "up"]
    software = dict(zip(
        (r["ip"] for r in live),
        await asyncio.gather(*[software_of(r) for r in live]),
    ))

    # Upsert all hosts into DB — alive ones with full info, non-responding as unknown
    async with AsyncSessionLocal() as session:
        silent = [r["ip"] for r in results if r["status"] != "up"]
        known: set[str] = set()
        for start in range(0, len(silent), _LOOKUP_CHUNK):
            chunk = silent[start:start + _LOOKUP_CHUNK]
            rows = await session.execute(select(Device.ip_address).where(Device.ip_address.in_(chunk)))
            known.update(row[0] for row in rows)
        now = datetime.now(timezone.utc)

        for r in results:
            if r["status"] == "up":
                cred_id = r.pop("_credential_id", None)
                device = await upsert_device(session, r["ip"], r, cred_id)

                sw_names = software.get(r["ip"])
                if sw_names:
                    existing = await session.execute(
                        select(InstalledSoftware.software_name).where(InstalledSoftware.device_id == device.id)
                    )
                    existing_set = {row[0] for row in existing}
                    now = datetime.now(timezone.utc)
                    for name in sw_names:
                        if name and name not in existing_set:
                            session.add(InstalledSoftware(device_id=device.id, software_name=name, discovered_at=now))
            else:
                r.pop("_credential_id", None)
                # Store non-responding IPs as unknown so the poller monitors
                # them. Same rule as upsert_unknown_device, looked up in bulk.
                if r["ip"] not in known:
                    known.add(r["ip"])
                    session.add(Device(ip_address=r["ip"], status="unknown", created_at=now, updated_at=now))

        grouped = moved = 0
        if group_id is not None:
            # Give the just-added unknown devices their ids before pinning.
            await session.flush()
            grouped, moved = await _pin_devices_to_group(
                session, [r["ip"] for r in results], group_id
            )
        await session.commit()

    # CSV columns (Task 6.1): standard fields and custom fields, applied to
    # the devices the scan has just saved. Unknown addresses are skipped.
    if csv_rows:
        from app.api.routes.custom_fields import apply_rows
        async with AsyncSessionLocal() as session:
            applied = await apply_rows(session, None, csv_rows)
            await session.commit()
        if on_csv_applied:
            on_csv_applied(applied)

    # Protocol and service detection (Task 6.1), live hosts only.
    if detect_services:
        import discovery_probes
        live_ips = [r["ip"] for r in results if r["status"] == "up"]
        if on_probing:
            on_probing(len(live_ips))
        found = await discovery_probes.probe_hosts(live_ips)
        async with AsyncSessionLocal() as session:
            ids = dict((await session.execute(
                select(Device.ip_address, Device.id).where(Device.ip_address.in_(live_ips))
            )).all()) if live_ips else {}
            for ip, res in found.items():
                if ip in ids:
                    await discovery_probes.save_services(session, ids[ip], res)
            await session.commit()
        for r in results:
            res = found.get(r["ip"])
            if res:
                r["services"] = sorted({s["service"] for s in res["services"]})
                r["roles"] = res["roles"]

    if group_id is not None:
        if on_grouped:
            on_grouped({"added": grouped, "moved": moved, "total": len(results)})
        await audit.record_standalone(
            "discovery.devices.grouped",
            object_type="subnet_group", object_id=str(group_id), object_label=str(group_id),
            detail={
                "group_id": group_id, "subnet": subnet,
                "address_count": len(results), "added_count": grouped, "moved_count": moved,
            },
        )

    return results


# ---------------------------------------------------------------------------
# 6. CLI entry point
# ---------------------------------------------------------------------------

async def main():
    subnet = sys.argv[1] if len(sys.argv) > 1 else "192.168.1.0/24"
    cred_id = int(sys.argv[2]) if len(sys.argv) > 2 else None
    print(f"Scanning {subnet} ...")
    results = await run_scan(subnet, cred_id)
    up = [r for r in results if r["status"] == "up"]
    down = [r for r in results if r["status"] == "down"]
    print(f"\nScan complete: {len(up)} up, {len(down)} down, {len(results)} total\n")
    for r in results:
        icon = "+" if r["status"] == "up" else "-"
        print(f"  [{icon}] {r['ip']:18s} {r.get('detail', '')}")


if __name__ == "__main__":
    asyncio.run(main())

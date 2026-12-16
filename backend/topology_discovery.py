"""
Continuous L2/L3 topology discovery (Task 6.2, RFP #2 and #29).

Every SNMP-managed device (v2c or v3) is walked for:

    LLDP    lldpRemTable + lldpRemManAddrTable + lldpLocPortTable
    CDP     cdpCacheTable                         (Cisco)
    FDP     snFdpCacheTable                       (Foundry / Brocade / Ruckus ICX)
    SONMP   s5EnMsTopNmmTable                     (Nortel / Avaya / Extreme)
    FDB     dot1dTpFdbPort and dot1qTpFdbPort, via dot1dBasePortIfIndex
    ARP     ipNetToMediaPhysAddress               (IP <-> MAC, joined onto the FDB)
    L3      ipAdEntNetMask, ipRouteTable          (subnets, next hops, default gateway)
    MACs    ifPhysAddress                         (to recognise a probed device by MAC)

and the results become links with a protocol and a confidence:

    lldp 95   cdp 95   fdp 90   sonmp 85
    fdb  70   (an edge port that has learned one MAC; 55 for two to FDB_EDGE_MAX)
    gateway 45   arp 35   inferred 15 (orphan joined to the most common gateway)

A pair found several ways keeps the highest confidence and lists every
protocol in ``evidence``. Once a device has a link of 55 or better, its weak
ARP and inferred links are dropped: they only ever stood in for the real
attachment point. Links are upserted, not rebuilt: ``first_seen_at`` stays,
``last_seen_at`` moves, and a discovered link not seen within the age-out
window is removed. Manual links are never touched.

The parsing and link building are pure functions (``parse_probe``,
``build_links``) so they can be tested without an agent.
"""

import asyncio
import ipaddress
import logging
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, text

from app.core.database import AsyncSessionLocal
from app.core.security import decrypt_value
from app.models.credential import Credential
from app.models.device import Device
from app.models.device_credential import device_credentials
from app.models.discovery import MacForwardingEntry, Subnet, TopologySettings
from app.models.topology_link import TopologyLink
from app.snmp.auth import SnmpAuth, as_bytes, as_int, as_str, index_of, mac_str, walk

log = logging.getLogger("topology_discovery")

CONCURRENCY = max(1, int(os.environ.get("TOPOLOGY_CONCURRENCY", "16")))
FDB_EDGE_MAX = max(1, int(os.environ.get("TOPOLOGY_FDB_EDGE_MAX", "4")))
MAX_FDB_PER_DEVICE = 20000
RUN_LOCK = 7_204_116

CONFIDENCE = {"lldp": 95, "cdp": 95, "fdp": 90, "sonmp": 85, "fdb": 70,
              "gateway": 45, "arp": 35, "inferred": 15}
STRONG = 55

OID = {
    "if_name": "1.3.6.1.2.1.31.1.1.1.1",
    "if_descr": "1.3.6.1.2.1.2.2.1.2",
    "if_mac": "1.3.6.1.2.1.2.2.1.6",
    "arp": "1.3.6.1.2.1.4.22.1.2",
    "lldp_chassis": "1.0.8802.1.1.2.1.4.1.1.5",
    "lldp_port_id": "1.0.8802.1.1.2.1.4.1.1.7",
    "lldp_port_desc": "1.0.8802.1.1.2.1.4.1.1.8",
    "lldp_sys_name": "1.0.8802.1.1.2.1.4.1.1.9",
    "lldp_man_addr": "1.0.8802.1.1.2.1.4.2.1.4",
    "lldp_loc_port_id": "1.0.8802.1.1.2.1.3.7.1.3",
    "lldp_loc_port_desc": "1.0.8802.1.1.2.1.3.7.1.4",
    "cdp_address": "1.3.6.1.4.1.9.9.23.1.2.1.1.4",
    "cdp_device_id": "1.3.6.1.4.1.9.9.23.1.2.1.1.6",
    "cdp_port": "1.3.6.1.4.1.9.9.23.1.2.1.1.7",
    "cdp_platform": "1.3.6.1.4.1.9.9.23.1.2.1.1.8",
    "fdp_device_id": "1.3.6.1.4.1.1991.1.1.3.20.1.2.1.1.3",
    "fdp_address": "1.3.6.1.4.1.1991.1.1.3.20.1.2.1.1.5",
    "fdp_port": "1.3.6.1.4.1.1991.1.1.3.20.1.2.1.1.7",
    "sonmp_ip": "1.3.6.1.4.1.45.1.6.13.2.1.1.3",
    "fdb_port": "1.3.6.1.2.1.17.4.3.1.2",
    "qfdb_port": "1.3.6.1.2.1.17.7.1.2.2.1.2",
    "bridge_ifindex": "1.3.6.1.2.1.17.1.4.1.2",
    "ip_mask": "1.3.6.1.2.1.4.20.1.3",
    "route_next_hop": "1.3.6.1.2.1.4.21.1.7",
    "route_type": "1.3.6.1.2.1.4.21.1.8",
    "route_mask": "1.3.6.1.2.1.4.21.1.11",
}


# ── probing ─────────────────────────────────────────────────────────────────

async def probe_raw(ip: str, auth: SnmpAuth, port: int = 161) -> dict[str, list]:
    """Every table above, as {name: [(oid, value), ...]}."""
    from pysnmp.hlapi.asyncio import SnmpEngine
    engine = SnmpEngine()
    try:
        sem = asyncio.Semaphore(4)

        async def one(name, oid):
            async with sem:
                return name, await walk(ip, auth, oid, engine=engine, deadline=60, port=port,
                                        max_rows=MAX_FDB_PER_DEVICE)
        pairs = await asyncio.gather(*[one(n, o) for n, o in OID.items()])
    finally:
        engine.transportDispatcher.closeDispatcher()
    return dict(pairs)


def _ip_from_bytes(b: bytes | None) -> str | None:
    if b and len(b) == 4:
        return str(ipaddress.IPv4Address(b))
    if b and len(b) == 16:
        return str(ipaddress.IPv6Address(b))
    return None


def _ip_from_index(parts: list[str]) -> str | None:
    try:
        nums = [int(p) for p in parts]
        if len(nums) == 4 and all(0 <= n <= 255 for n in nums):
            return ".".join(map(str, nums))
    except ValueError:
        pass
    return None


def _mac_from_index(parts: list[str]) -> str | None:
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    if len(nums) != 6 or not all(0 <= n <= 255 for n in nums):
        return None
    return ":".join(f"{n:02x}" for n in nums)


def _rows(raw, name):
    base = OID[name]
    return [(index_of(o, base), v) for o, v in raw.get(name, [])]


def _text_or_mac(v) -> str | None:
    b = as_bytes(v)
    if b is not None and len(b) == 6 and any(c < 32 or c > 126 for c in b):
        return mac_str(b)
    return as_str(v)


def parse_probe(raw: dict[str, list]) -> dict:
    """Turn the walked tables into neighbours, FDB rows, ARP pairs and subnets."""
    if_names: dict[int, str] = {}
    for idx, v in _rows(raw, "if_descr"):
        if idx.isdigit() and as_str(v):
            if_names[int(idx)] = as_str(v)
    for idx, v in _rows(raw, "if_name"):
        if idx.isdigit() and as_str(v):
            if_names[int(idx)] = as_str(v)
    own_macs = {m for m in (mac_str(as_bytes(v)) for _, v in _rows(raw, "if_mac"))
                if m and m != "00:00:00:00:00:00"}

    arp: dict[str, str] = {}
    for idx, v in _rows(raw, "arp"):
        parts = idx.split(".")
        ip = _ip_from_index(parts[1:])
        mac = mac_str(as_bytes(v))
        if ip and mac and mac not in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
            arp[ip] = mac

    neighbors: list[dict] = []
    # LLDP: index timeMark.localPortNum.remIndex
    loc_port = {}
    for name in ("lldp_loc_port_id", "lldp_loc_port_desc"):
        for idx, v in _rows(raw, name):
            if idx.isdigit() and _text_or_mac(v):
                loc_port.setdefault(int(idx), _text_or_mac(v))
    lldp: dict[tuple, dict] = defaultdict(dict)
    for col, key in (("lldp_chassis", "chassis"), ("lldp_port_id", "port_id"),
                     ("lldp_port_desc", "port_desc"), ("lldp_sys_name", "sys_name")):
        for idx, v in _rows(raw, col):
            parts = idx.split(".")
            if len(parts) >= 3:
                lldp[(parts[1], parts[2])][key] = _text_or_mac(v)
    for idx, _ in _rows(raw, "lldp_man_addr"):
        parts = idx.split(".")
        # timeMark.localPort.remIndex.addrSubtype.addrLen.addr...
        if len(parts) >= 9 and parts[3] == "1" and parts[4] == "4":
            lldp[(parts[1], parts[2])].setdefault("ip", _ip_from_index(parts[5:9]))
    for (lport, _), n in lldp.items():
        local = if_names.get(int(lport)) if lport.isdigit() else None
        neighbors.append({
            "protocol": "lldp", "ip": n.get("ip"), "name": n.get("sys_name"),
            "mac": n.get("chassis") if n.get("chassis") and len(n["chassis"]) == 17 else None,
            "local_port": local or (loc_port.get(int(lport)) if lport.isdigit() else None),
            "remote_port": n.get("port_desc") or n.get("port_id"),
        })

    # CDP and FDP: index ifIndex.deviceIndex
    for proto, a, d, p in (("cdp", "cdp_address", "cdp_device_id", "cdp_port"),
                           ("fdp", "fdp_address", "fdp_device_id", "fdp_port")):
        table: dict[str, dict] = defaultdict(dict)
        for idx, v in _rows(raw, a):
            table[idx]["ip"] = _ip_from_bytes(as_bytes(v))
        for idx, v in _rows(raw, d):
            table[idx]["name"] = as_str(v)
        for idx, v in _rows(raw, p):
            table[idx]["remote_port"] = as_str(v)
        if proto == "cdp":
            for idx, v in _rows(raw, "cdp_platform"):
                table[idx]["platform"] = as_str(v)
        for idx, n in table.items():
            ifx = idx.split(".")[0]
            neighbors.append({
                "protocol": proto, "ip": n.get("ip"), "name": n.get("name"), "mac": None,
                "local_port": if_names.get(int(ifx)) if ifx.isdigit() else None,
                "remote_port": n.get("remote_port"), "platform": n.get("platform"),
            })

    # SONMP: index slot.port.a.b.c.d.segId; the topology table also lists the
    # agent itself on slot 0 port 0, which is skipped.
    for idx, v in _rows(raw, "sonmp_ip"):
        parts = idx.split(".")
        if len(parts) < 7 or parts[0] == "0":
            continue
        ip = _ip_from_bytes(as_bytes(v)) or as_str(v) or _ip_from_index(parts[2:6])
        neighbors.append({"protocol": "sonmp", "ip": ip, "name": None, "mac": None,
                          "local_port": f"{parts[0]}/{parts[1]}", "remote_port": None})

    # FDB: bridge port -> ifIndex -> name; Q-BRIDGE carries the VLAN (fdb id).
    bp_if = {int(i): as_int(v) for i, v in _rows(raw, "bridge_ifindex") if i.isdigit()}
    fdb: dict[tuple[str, int], dict] = {}
    for idx, v in _rows(raw, "qfdb_port"):
        parts = idx.split(".")
        mac = _mac_from_index(parts[1:]) if len(parts) == 7 else None
        bp = as_int(v)
        if mac and bp:
            ifx = bp_if.get(bp, bp)
            fdb[(mac, int(parts[0]))] = {"mac": mac, "vlan": int(parts[0]), "if_index": ifx,
                                         "port": if_names.get(ifx)}
    for idx, v in _rows(raw, "fdb_port"):
        mac = _mac_from_index(idx.split("."))
        bp = as_int(v)
        if mac and bp and not any(k[0] == mac for k in fdb):
            ifx = bp_if.get(bp, bp)
            fdb[(mac, 0)] = {"mac": mac, "vlan": 0, "if_index": ifx, "port": if_names.get(ifx)}
    per_port = defaultdict(int)
    for e in fdb.values():
        per_port[e["if_index"]] += 1
    mac_ip = {m: ip for ip, m in arp.items()}
    for e in fdb.values():
        e["port_mac_count"] = per_port[e["if_index"]]
        e["ip"] = mac_ip.get(e["mac"])

    # L3: interface subnets, routes and the default gateway.
    subnets: dict[str, dict] = {}
    for idx, v in _rows(raw, "ip_mask"):
        ip, mask = _ip_from_index(idx.split(".")), as_str(v)
        if not ip or not mask:
            continue
        try:
            net = ipaddress.IPv4Network(f"{ip}/{mask}", strict=False)
        except ValueError:
            continue
        if _useful(net):
            subnets[str(net)] = {"cidr": str(net), "source": "connected", "gateway_ip": ip}
    masks = {i: as_str(v) for i, v in _rows(raw, "route_mask")}
    types = {i: as_int(v) for i, v in _rows(raw, "route_type")}
    gateway = None
    for idx, v in _rows(raw, "route_next_hop"):
        dest = _ip_from_index(idx.split("."))
        hop = as_str(v)
        if dest == "0.0.0.0":
            if hop and hop != "0.0.0.0":
                gateway = hop
            continue
        if not dest or not masks.get(idx):
            continue
        try:
            net = ipaddress.IPv4Network(f"{dest}/{masks[idx]}", strict=False)
        except ValueError:
            continue
        if _useful(net) and str(net) not in subnets:
            direct = types.get(idx) == 3
            subnets[str(net)] = {"cidr": str(net), "source": "connected" if direct else "route",
                                 "gateway_ip": None if direct else hop}
    return {"if_names": if_names, "own_macs": own_macs, "arp": arp, "neighbors": neighbors,
            "fdb": list(fdb.values()), "subnets": list(subnets.values()), "gateway": gateway}


def _useful(net: ipaddress.IPv4Network) -> bool:
    return not (net.prefixlen in (0, 32) or net.is_loopback or net.is_link_local
                or net.is_multicast or net.network_address.is_unspecified)


# ── link building ───────────────────────────────────────────────────────────

def build_links(probes: dict[int, dict], devices: list[dict]) -> dict:
    """{(a, b): {...}} for a < b, from parsed probes keyed by device id.

    ``devices`` are {"id", "ip_address", "hostname"} for the whole inventory.
    """
    ip_to = {d["ip_address"]: d["id"] for d in devices}
    name_to: dict[str, int] = {}
    for d in devices:
        h = (d.get("hostname") or "").strip().lower()
        if h:
            name_to.setdefault(h, d["id"])
            name_to.setdefault(h.split(".")[0], d["id"])
    mac_to: dict[str, int] = {}
    for did, p in probes.items():
        for m in p["own_macs"]:
            mac_to.setdefault(m, did)
    for p in probes.values():
        for ip, m in p["arp"].items():
            if ip in ip_to:
                mac_to.setdefault(m, ip_to[ip])

    links: dict[tuple[int, int], dict] = {}

    def add(a, b, proto, a_if=None, b_if=None, extra=None):
        if a is None or b is None or a == b:
            return
        key, swap = ((a, b), False) if a < b else ((b, a), True)
        src_if, tgt_if = (b_if, a_if) if swap else (a_if, b_if)
        conf = CONFIDENCE[proto] if extra is None or "confidence" not in extra else extra["confidence"]
        cur = links.get(key)
        if cur is None:
            links[key] = {"protocol": proto, "confidence": conf, "protocols": {proto},
                          "source_interface": src_if, "target_interface": tgt_if,
                          "detail": [extra] if extra else []}
            return
        cur["protocols"].add(proto)
        if extra:
            cur["detail"].append(extra)
        if conf > cur["confidence"]:
            cur["protocol"], cur["confidence"] = proto, conf
            cur["source_interface"] = src_if or cur["source_interface"]
            cur["target_interface"] = tgt_if or cur["target_interface"]
        else:
            cur["source_interface"] = cur["source_interface"] or src_if
            cur["target_interface"] = cur["target_interface"] or tgt_if

    def resolve(n):
        if n.get("ip") and n["ip"] in ip_to:
            return ip_to[n["ip"]]
        name = (n.get("name") or "").strip().lower()
        if name:
            # CDP device ids often carry a serial in brackets or a domain.
            name = name.split("(")[0].strip()
            if name in name_to:
                return name_to[name]
            if name.split(".")[0] in name_to:
                return name_to[name.split(".")[0]]
        if n.get("mac") and n["mac"] in mac_to:
            return mac_to[n["mac"]]
        return None

    for did, p in probes.items():
        for n in p["neighbors"]:
            add(did, resolve(n), n["protocol"], n.get("local_port"), n.get("remote_port"))

    for did, p in probes.items():
        for e in p["fdb"]:
            target = mac_to.get(e["mac"]) or (ip_to.get(e["ip"]) if e.get("ip") else None)
            count = e.get("port_mac_count") or 0
            if target is None or target == did or count == 0 or count > FDB_EDGE_MAX:
                continue
            add(did, target, "fdb", e.get("port"), None,
                {"confidence": CONFIDENCE["fdb"] if count == 1 else STRONG})

    gateways = {}
    for did, p in probes.items():
        gw = p.get("gateway")
        if gw and gw in ip_to:
            gateways[did] = ip_to[gw]
            add(did, ip_to[gw], "gateway")
    for did, p in probes.items():
        for ip in p["arp"]:
            if ip in ip_to:
                add(did, ip_to[ip], "arp")

    # Weak links only stand in for a real attachment point; drop them once
    # one is known for either end that is not itself a probed device.
    strong = defaultdict(int)
    for (a, b), l in links.items():
        if l["confidence"] >= STRONG:
            strong[a] += 1
            strong[b] += 1
    for key in [k for k, l in links.items() if l["confidence"] < STRONG and l["protocol"] == "arp"]:
        a, b = key
        endpoint = b if a in probes and b not in probes else a if b in probes and a not in probes else None
        if endpoint is not None and strong[endpoint]:
            links.pop(key)

    # Anything still unconnected joins the most common gateway, as before.
    connected = {x for k in links for x in k}
    counts = defaultdict(int)
    for gw in gateways.values():
        counts[gw] += 1
    if counts:
        primary = max(counts, key=counts.get)
        for d in devices:
            if d["id"] not in connected and d["id"] != primary:
                add(d["id"], primary, "inferred")
    return links


# ── persistence ─────────────────────────────────────────────────────────────

async def get_settings(session) -> TopologySettings:
    s = await session.get(TopologySettings, 1)
    if s is None:
        s = TopologySettings(id=1)
        session.add(s)
        await session.flush()
    return s


async def _load_targets(session) -> dict[int, tuple[Device, SnmpAuth]]:
    rows = (await session.execute(
        select(Device, Credential)
        .join(device_credentials, Device.id == device_credentials.c.device_id)
        .join(Credential, Credential.id == device_credentials.c.credential_id)
        .where(Credential.type.in_(["snmp_v2c", "snmp_v3"]))
        .where(Device.snmp_status == "on")
        .order_by(Device.id, Credential.id)
    )).all()
    out = {}
    for dev, cred in rows:
        if dev.id in out:
            continue
        auth = SnmpAuth.from_credential(cred, decrypt_value)
        if auth is not None:
            out[dev.id] = (dev, auth)
    return out


async def run_topology_discovery(*, probe=None, device_ids: list[int] | None = None) -> dict:
    """One full pass. ``probe(ip, auth)`` may be replaced in tests.

    Returns {"status": "busy"} if another pass holds the run lock.
    """
    probe = probe or probe_raw
    started = time.monotonic()
    async with AsyncSessionLocal() as lock_session:
        got = (await lock_session.execute(text("SELECT pg_try_advisory_lock(:k)"),
                                          {"k": RUN_LOCK})).scalar()
        if not got:
            return {"status": "busy", "detail": "Topology discovery is already running"}
        try:
            return await _run(probe, device_ids, started)
        finally:
            await lock_session.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": RUN_LOCK})
            await lock_session.commit()


async def _run(probe, device_ids, started) -> dict:
    async with AsyncSessionLocal() as session:
        targets = await _load_targets(session)
        settings = await get_settings(session)
        age_out = timedelta(hours=settings.age_out_hours)
        devices = [{"id": d.id, "ip_address": d.ip_address, "hostname": d.hostname}
                   for d in (await session.execute(select(Device))).scalars()]
        await session.commit()
    if device_ids is not None:
        targets = {k: v for k, v in targets.items() if k in set(device_ids)}

    sem = asyncio.Semaphore(CONCURRENCY)

    async def one(did):
        dev, auth = targets[did]
        async with sem:
            try:
                return did, parse_probe(await probe(dev.ip_address, auth))
            except Exception as e:  # one bad agent must not end the pass
                log.warning("Topology probe failed for %s: %r", dev.ip_address, e)
                return did, None
    probes = {did: p for did, p in await asyncio.gather(*[one(d) for d in targets]) if p}

    links = build_links(probes, devices) if probes else {}
    now = datetime.now(timezone.utc)
    by_proto = defaultdict(int)
    for l in links.values():
        by_proto[l["protocol"]] += 1
    created = updated = aged = 0

    async with AsyncSessionLocal() as session:
        existing: dict[tuple[int, int], TopologyLink] = {}
        dupes = []
        for l in (await session.execute(select(TopologyLink).where(
                TopologyLink.link_type == "discovered").order_by(TopologyLink.id))).scalars():
            key = tuple(sorted((l.source_device_id, l.target_device_id)))
            if key in existing:
                dupes.append(l.id)
            else:
                existing[key] = l
        if dupes:
            await session.execute(delete(TopologyLink).where(TopologyLink.id.in_(dupes)))
        for key, l in links.items():
            evidence = {"protocols": sorted(l["protocols"])}
            row = existing.get(key)
            if row is None:
                session.add(TopologyLink(
                    source_device_id=key[0], target_device_id=key[1],
                    source_interface=(l["source_interface"] or None) and l["source_interface"][:100],
                    target_interface=(l["target_interface"] or None) and l["target_interface"][:100],
                    link_type="discovered", protocol=l["protocol"], confidence=l["confidence"],
                    evidence=evidence, first_seen_at=now, last_seen_at=now))
                created += 1
            else:
                if row.source_device_id != key[0]:
                    row.source_device_id, row.target_device_id = key
                row.source_interface = (l["source_interface"] or "")[:100] or None
                row.target_interface = (l["target_interface"] or "")[:100] or None
                row.protocol, row.confidence, row.evidence = l["protocol"], l["confidence"], evidence
                row.last_seen_at = now
                row.first_seen_at = row.first_seen_at or now
                updated += 1
        aged = (await session.execute(delete(TopologyLink).where(
            TopologyLink.link_type == "discovered",
            (TopologyLink.last_seen_at.is_(None)) | (TopologyLink.last_seen_at < now - age_out),
        ))).rowcount or 0

        # MAC forwarding tables: replaced per device that answered.
        mac_to_dev = {}
        ip_to = {d["ip_address"]: d["id"] for d in devices}
        for p in probes.values():
            for ip, m in p["arp"].items():
                if ip in ip_to:
                    mac_to_dev.setdefault(m, ip_to[ip])
        fdb_rows = 0
        for did, p in probes.items():
            if not p["fdb"]:
                continue
            await session.execute(delete(MacForwardingEntry).where(
                MacForwardingEntry.device_id == did))
            for e in p["fdb"][:MAX_FDB_PER_DEVICE]:
                session.add(MacForwardingEntry(
                    device_id=did, mac=e["mac"], vlan=e["vlan"], port=(e.get("port") or "")[:100] or None,
                    if_index=e.get("if_index"), ip_address=e.get("ip"),
                    matched_device_id=mac_to_dev.get(e["mac"]),
                    port_mac_count=e.get("port_mac_count"), last_seen_at=now))
                fdb_rows += 1
        await session.execute(delete(MacForwardingEntry).where(
            MacForwardingEntry.last_seen_at < now - age_out))

        # Subnets: connected beats route; manual rows are left alone.
        learned: dict[str, dict] = {}
        for did, p in probes.items():
            for sn in p["subnets"]:
                cur = learned.get(sn["cidr"])
                if cur is None or (cur["source"] == "route" and sn["source"] == "connected"):
                    learned[sn["cidr"]] = {**sn, "device_id": did}
        known = {s.cidr: s for s in (await session.execute(select(Subnet))).scalars()}
        new_subnets = 0
        for cidr, sn in learned.items():
            row = known.get(cidr)
            if row is None:
                session.add(Subnet(cidr=cidr, source=sn["source"], gateway_ip=sn.get("gateway_ip"),
                                   learned_from_device_id=sn["device_id"],
                                   first_seen_at=now, last_seen_at=now))
                new_subnets += 1
            elif row.source != "manual":
                if sn["source"] == "connected" or row.source == "route":
                    row.source = sn["source"]
                    row.gateway_ip = sn.get("gateway_ip") or row.gateway_ip
                    row.learned_from_device_id = sn["device_id"]
                row.last_seen_at = now
            else:
                row.last_seen_at = now
        aged_subnets = (await session.execute(delete(Subnet).where(
            Subnet.source != "manual", Subnet.last_seen_at < now - age_out))).rowcount or 0

        result = {
            "status": "ok", "devices_scanned": len(probes), "devices_targeted": len(targets),
            "links": len(links), "created": created, "updated": updated, "aged_out": aged,
            "by_protocol": dict(by_proto), "fdb_entries": fdb_rows,
            "subnets": len(learned), "subnets_new": new_subnets, "subnets_aged_out": aged_subnets,
            "neighbors": sum(len(p["neighbors"]) for p in probes.values()),
            "seconds": round(time.monotonic() - started, 1),
            # Kept for the old response shape.
            "discovered": len(links),
            "methods": ["lldp", "cdp", "fdp", "sonmp", "fdb", "arp", "gateway"],
        }
        settings = await get_settings(session)
        settings.last_run_at = now
        settings.last_result = result
        await session.commit()
    log.info("Topology: %s", result)
    return result

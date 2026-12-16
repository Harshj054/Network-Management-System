"""Faceplate templates matched on vendor and model (Task 7.3, RFP #33).

A template is a list of port groups. Each group has a regex whose LAST
capture group is the port number, a count, a row count and a connector
kind (rj45, sfp, sfpp, qsfp, console, mgmt). With two rows, odd ports sit on
top and even ports below, the way most switches number them. Anything the
templates do not cover gets the generic grid built from the interface list.
"""
import re

T = re.IGNORECASE


def _g(label, pattern, count, rows=1, kind="rj45", start=1):
    return {"label": label, "pattern": pattern, "count": count, "rows": rows, "kind": kind,
            "start": start}


TEMPLATES = [
    # ── Cisco ──
    {"key": "cisco-c9300-48", "label": "Cisco Catalyst 9300/3850 48-port",
     "vendor": r"cisco", "model": r"C9[23]00\S*-48|WS-C3850-48|C9200L?-48",
     "groups": [_g("Ports", r"^(Gi|GigabitEthernet|Tw|TwoGigabitEthernet|Te|TenGigabitEthernet)1/0/(\d+)$", 48, 2),
                _g("Uplinks", r"^(Te|TenGigabitEthernet|Gi|GigabitEthernet|Tw\w*|Fo\w*)1/1/(\d+)$", 4, 1, "sfpp")],
     "psus": 2, "fans": 3},
    {"key": "cisco-c9300-24", "label": "Cisco Catalyst 9300/3850 24-port",
     "vendor": r"cisco", "model": r"C9[23]00\S*-24|WS-C3850-24|C9200L?-24",
     "groups": [_g("Ports", r"^(Gi|GigabitEthernet|Tw\w*|Te\w*)1/0/(\d+)$", 24, 2),
                _g("Uplinks", r"^(Te|TenGigabitEthernet|Gi|GigabitEthernet)1/1/(\d+)$", 4, 1, "sfpp")],
     "psus": 2, "fans": 3},
    {"key": "cisco-c2960x-48", "label": "Cisco Catalyst 2960-X/XR 48-port",
     "vendor": r"cisco", "model": r"(WS-)?C2960X?R?-48",
     "groups": [_g("Ports", r"^(Gi|GigabitEthernet)1/0/(\d+)$", 48, 2),
                _g("Uplinks", r"^(Gi|GigabitEthernet|Te|TenGigabitEthernet)1/0/(\d+)$", 4, 1, "sfp", 49)],
     "psus": 1, "fans": 1},
    {"key": "cisco-c2960x-24", "label": "Cisco Catalyst 2960-X/XR 24-port",
     "vendor": r"cisco", "model": r"(WS-)?C2960X?R?-24",
     "groups": [_g("Ports", r"^(Gi|GigabitEthernet)1/0/(\d+)$", 24, 2),
                _g("Uplinks", r"^(Gi|GigabitEthernet|Te|TenGigabitEthernet)1/0/(\d+)$", 4, 1, "sfp", 25)],
     "psus": 1, "fans": 1},
    {"key": "cisco-c2960-24", "label": "Cisco Catalyst 2960 24-port (Fast Ethernet)",
     "vendor": r"cisco", "model": r"(WS-)?C2960[-A-Z]*-24(TT|TC|PC|LC|LT)",
     "groups": [_g("Ports", r"^(Fa|FastEthernet)0/(\d+)$", 24, 2),
                _g("Uplinks", r"^(Gi|GigabitEthernet)0/(\d+)$", 2, 1, "sfp")],
     "psus": 1, "fans": 1},
    {"key": "cisco-isr4300", "label": "Cisco ISR 4300",
     "vendor": r"cisco", "model": r"ISR43\d\d",
     "groups": [_g("WAN/LAN", r"^(Gi|GigabitEthernet)0/0/(\d+)$", 4, 1, "rj45", 0)],
     "psus": 1, "fans": 1},
    # ── Juniper ──
    {"key": "juniper-ex-48", "label": "Juniper EX 48-port",
     "vendor": r"juniper", "model": r"EX(2200|2300|3300|3400|4300)-48",
     "groups": [_g("Ports", r"^ge-0/0/(\d+)$", 48, 2, "rj45", 0),
                _g("Uplinks", r"^(xe|ge)-0/[12]/(\d+)$", 4, 1, "sfpp", 0)],
     "psus": 2, "fans": 2},
    {"key": "juniper-ex-24", "label": "Juniper EX 24-port",
     "vendor": r"juniper", "model": r"EX(2200|2300|3300|3400|4300)-24",
     "groups": [_g("Ports", r"^ge-0/0/(\d+)$", 24, 2, "rj45", 0),
                _g("Uplinks", r"^(xe|ge)-0/[12]/(\d+)$", 4, 1, "sfpp", 0)],
     "psus": 1, "fans": 2},
    # ── Fortinet ──
    {"key": "fortigate-60", "label": "FortiGate 60E/60F",
     "vendor": r"fortinet", "model": r"F(G|GT|W)-?6[01][EF]",
     "named": ["wan1", "wan2", "dmz", "internal1", "internal2", "internal3", "internal4",
               "internal5", "internal"],
     "psus": 1, "fans": 0},
    {"key": "fortigate-100f", "label": "FortiGate 100F/101F",
     "vendor": r"fortinet", "model": r"FG-?10[01]F",
     "groups": [_g("Ports", r"^port(\d+)$", 20, 2)],
     "named": ["wan1", "wan2", "dmz", "mgmt", "ha1", "ha2"],
     "psus": 2, "fans": 3},
    # ── HPE Aruba ──
    {"key": "aruba-2530-48", "label": "HPE Aruba 2530/2540/2930 48-port",
     "vendor": r"hp|aruba", "model": r"(2530|2540|2930[FM]?)-48|J97(78|81)A|JL25[46]A",
     "groups": [_g("Ports", r"^(\d+)$", 48, 2), _g("Uplinks", r"^(\d+)$", 4, 1, "sfp", 49)],
     "psus": 1, "fans": 1},
    {"key": "aruba-2530-24", "label": "HPE Aruba 2530/2540/2930 24-port",
     "vendor": r"hp|aruba", "model": r"(2530|2540|2930[FM]?)-24|J97(79|82)A|JL25[35]A",
     "groups": [_g("Ports", r"^(\d+)$", 24, 2), _g("Uplinks", r"^(\d+)$", 4, 1, "sfp", 25)],
     "psus": 1, "fans": 1},
    # ── MikroTik ──
    {"key": "mikrotik-crs", "label": "MikroTik CRS/CCR",
     "vendor": r"mikrotik", "model": r"CRS|CCR|RB\d",
     "groups": [_g("Ethernet", r"^ether(\d+)$", 24, 2),
                _g("SFP", r"^sfp(?:-sfpplus|plus)?(\d+)$", 4, 1, "sfpp")],
     "psus": 2, "fans": 2},
]

_VIRTUAL = re.compile(
    r"^(lo|loopback|null|vlan|vl\d|tunnel|tu\d|port-channel|po\d|bond|br-|bridge|docker|veth|"
    r"virbr|vmnet|ppp|gre|sit|teql|ip6tnl|ifb|wg|tap|tun|nve|vxlan|dummy|stack|cpu|"
    r"inloopback|sw0|isatap|teredo|6to4|ssl\.|npu|fortilink|vsys|ha$|any$)", T)


def match(vendor: str | None, model: str | None, sys_descr: str | None = None) -> dict | None:
    v = vendor or ""
    m = " ".join(x for x in (model, sys_descr) if x)
    for t in TEMPLATES:
        if re.search(t["vendor"], v, T) and re.search(t["model"], m, T):
            return t
    return None


def is_physical(name: str) -> bool:
    return bool(name) and not _VIRTUAL.search(name.strip())


def natural_key(s: str):
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", s or "")]


def layout(template: dict | None, interfaces: list[str]) -> tuple[list[dict], list[str]]:
    """Port groups with an interface name (or None) per slot, and the
    interfaces no slot claimed."""
    remaining = sorted(set(interfaces), key=natural_key)
    groups = []
    if template:
        for g in template.get("groups", []):
            rx = re.compile(g["pattern"], T)
            by_num = {}
            for name in remaining:
                mm = rx.match(name.strip())
                if mm:
                    by_num.setdefault(int(mm.groups()[-1]), name)
            ports = []
            for i in range(g["count"]):
                num = g["start"] + i
                name = by_num.get(num)
                ports.append({"num": num, "interface": name})
            used = {p["interface"] for p in ports if p["interface"]}
            remaining = [n for n in remaining if n not in used]
            groups.append({"label": g["label"], "kind": g["kind"], "rows": g["rows"], "ports": ports})
        if template.get("named"):
            named = [n for n in template["named"]]
            ports = []
            for i, nm in enumerate(named):
                hit = next((r for r in remaining if r.lower() == nm), None)
                if hit or not nm.startswith("internal") or nm[-1].isdigit():
                    ports.append({"num": i + 1, "label": nm, "interface": hit})
            used = {p["interface"] for p in ports if p["interface"]}
            remaining = [n for n in remaining if n not in used]
            groups.insert(0, {"label": "Interfaces", "kind": "rj45", "rows": 1, "ports": ports})
    else:
        phys = [n for n in remaining if is_physical(n)]
        if phys:
            rows = 2 if len(phys) > 12 else 1
            groups.append({"label": "Ports", "kind": "rj45", "rows": rows,
                           "ports": [{"num": i + 1, "interface": n} for i, n in enumerate(phys[:96])]})
            remaining = [n for n in remaining if n not in set(phys[:96])]
    return groups, remaining

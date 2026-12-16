"""CISCO-CLASS-BASED-QOS-MIB (Task 8.2, RFP #37).

Two halves: `build_tree` turns the service-policy and objects tables into
the policy -> class -> action hierarchy (a child policy hangs off the class
of its parent policy, which is what a nested/hierarchical policy is), and
`class_metrics` turns one round of statistics into per-class rows.
"""
from __future__ import annotations

from app.snmp.tables import num, text, walk_table

CBQOS = "1.3.6.1.4.1.9.9.166.1"
SERVICE_POLICY = f"{CBQOS}.1.1.1"     # 3 direction, 4 ifIndex
OBJECTS = f"{CBQOS}.5.1.1"            # 2 configIndex, 3 type, 4 parent
POLICYMAP_CFG = f"{CBQOS}.6.1.1"      # 1 name
CLASSMAP_CFG = f"{CBQOS}.7.1.1"       # 1 name, 3 info
QUEUEING_CFG = f"{CBQOS}.9.1.1"       # 1 bandwidth, 2 units
CM_STATS = f"{CBQOS}.15.1.1"
CM_COLS = {"pre_bytes": 6, "pre_bps": 7, "post_bytes": 10, "post_bps": 11,
           "drop_pkts": 14, "drop_bytes": 17, "drop_bps": 18}
QUEUE_STATS = f"{CBQOS}.18.1.1"
QUEUE_COLS = {"depth": 1, "max_depth": 2, "discard_bytes": 5, "discard_pkts": 8}
POLICE_STATS = f"{CBQOS}.17.1.1"
POLICE_COLS = {"conform_bps": 7, "exceed_bps": 14, "violate_bps": 21}
IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"
IF_HIGH_SPEED = "1.3.6.1.2.1.31.1.1.1.15"

OBJECT_TYPES = {1: "policymap", 2: "classmap", 3: "match", 4: "queueing", 5: "red",
                6: "shaping", 7: "police", 8: "set", 9: "compression", 10: "ipsla", 11: "account"}
DIRECTIONS = {1: "input", 2: "output"}
BW_UNITS = {1: "kbps", 2: "percent", 3: "percent_remaining", 4: "ratio_remaining",
            5: "per_thousand", 6: "per_million"}


def build_tree(policies: dict, objects: dict, pm_cfg: dict, cm_cfg: dict, q_cfg: dict,
               if_names: dict, if_speed: dict | None = None) -> list[dict]:
    """One dict per object, with its interface, direction and the path of
    class names from the outermost policy down to it."""
    nodes: dict[tuple[int, int], dict] = {}
    for idx, row in objects.items():
        try:
            pol, obj = (int(x) for x in idx.split("."))
        except ValueError:
            continue
        cfg = int(num(row.get(2)) or 0)
        kind = OBJECT_TYPES.get(int(num(row.get(3)) or 0), "other")
        name = None
        detail: dict = {}
        if kind == "policymap":
            name = text((pm_cfg.get(str(cfg)) or {}).get(1))
        elif kind == "classmap":
            c = cm_cfg.get(str(cfg)) or {}
            name = text(c.get(1))
            info = num(c.get(3))
            if info is not None:
                detail["match"] = {2: "match-all", 3: "match-any"}.get(int(info), "none")
        elif kind == "queueing":
            q = q_cfg.get(str(cfg)) or {}
            bw, unit = num(q.get(1)), num(q.get(2))
            if bw is not None:
                detail["bandwidth"] = bw
                detail["bandwidth_units"] = BW_UNITS.get(int(unit or 1), "kbps")
        sp = policies.get(str(pol)) or {}
        if_index = int(num(sp.get(4)) or 0) or None
        nodes[(pol, obj)] = {
            "policy_index": pol, "object_index": obj, "config_index": cfg,
            "parent_index": int(num(row.get(4)) or 0) or None, "object_type": kind,
            "name": name, "if_index": if_index,
            "interface": if_names.get(if_index) if if_index else None,
            "direction": DIRECTIONS.get(int(num(sp.get(3)) or 0)), "detail": detail,
        }
    # Paths, walking parents within the same service policy instance.
    for (pol, obj), n in nodes.items():
        chain, seen, cur = [], set(), n
        while cur is not None and (cur["policy_index"], cur["object_index"]) not in seen:
            seen.add((cur["policy_index"], cur["object_index"]))
            if cur["object_type"] in ("policymap", "classmap") and cur["name"]:
                chain.append(cur["name"])
            p = cur["parent_index"]
            cur = nodes.get((pol, p)) if p else None
        n["detail"]["path"] = " / ".join(reversed(chain))
        n["detail"]["depth"] = sum(1 for _ in chain) - 1
        if n["object_type"] == "queueing" and if_speed and n["if_index"]:
            mbps = if_speed.get(n["if_index"])
            if mbps:
                n["detail"]["if_speed_mbps"] = mbps
    # Each node's enclosing policy and class, for labels.
    for (pol, obj), n in nodes.items():
        cls = n if n["object_type"] == "classmap" else nodes.get((pol, n["parent_index"] or 0))
        pm = nodes.get((pol, cls["parent_index"] or 0)) if cls else None
        n["detail"]["class"] = cls["name"] if cls and cls["object_type"] == "classmap" else None
        n["detail"]["policy"] = pm["name"] if pm and pm["object_type"] == "policymap" else None
    return sorted(nodes.values(), key=lambda n: (n["policy_index"], n["object_index"]))


def bandwidth_bps(node: dict) -> float | None:
    d = node.get("detail") or {}
    bw, unit = d.get("bandwidth"), d.get("bandwidth_units")
    if bw is None:
        return None
    if unit == "kbps":
        return bw * 1000.0
    if unit == "percent" and d.get("if_speed_mbps"):
        return d["if_speed_mbps"] * 1e6 * bw / 100.0
    return None


def _delta(prev: dict, key, value, elapsed):
    old = prev.get(key)
    if old is None or value is None or elapsed <= 0 or value < old:
        return None
    return value - old


def class_metrics(tree: list[dict], cm: dict, queue: dict, police: dict,
                  prev: dict, elapsed: float) -> tuple[list[tuple[str, float, dict]], dict]:
    """Rows for one statistics round, and the counters to diff next time."""
    out: list[tuple[str, float, dict]] = []
    counters: dict = {}
    by_key = {(n["policy_index"], n["object_index"]): n for n in tree}
    queue_of_class: dict = {}
    for n in tree:
        if n["object_type"] == "queueing" and n["parent_index"]:
            queue_of_class[(n["policy_index"], n["parent_index"])] = n

    def labels(n):
        d = n["detail"]
        return {"policy": d.get("policy") or "", "class": d.get("class") or n.get("name") or "",
                "path": d.get("path") or "", "interface": n.get("interface") or str(n.get("if_index") or ""),
                "direction": n.get("direction") or ""}

    for idx, row in cm.items():
        key = tuple(int(x) for x in idx.split("."))
        n = by_key.get(key)
        if n is None or n["object_type"] != "classmap":
            continue
        v = {k: num(row.get(c)) for k, c in CM_COLS.items()}
        lb = labels(n)
        for name in ("pre_bps", "post_bps", "drop_bps"):
            if v[name] is not None:
                out.append((f"cbqos_{name}", v[name], lb))
        for c in ("pre_bytes", "drop_bytes", "drop_pkts"):
            counters[(idx, c)] = v[c]
        d_pkts = _delta(prev, (idx, "drop_pkts"), v["drop_pkts"], elapsed)
        if d_pkts is not None:
            out.append(("cbqos_drop_pkts", d_pkts, lb))
        d_pre = _delta(prev, (idx, "pre_bytes"), v["pre_bytes"], elapsed)
        d_drop = _delta(prev, (idx, "drop_bytes"), v["drop_bytes"], elapsed)
        if d_pre and d_drop is not None:
            out.append(("cbqos_drop_pct", round(100.0 * d_drop / d_pre, 3), lb))
        q = queue_of_class.get(key)
        bw = bandwidth_bps(q) if q else None
        if bw and v["post_bps"] is not None:
            out.append(("cbqos_util_pct", round(100.0 * v["post_bps"] / bw, 2), lb))
    for idx, row in queue.items():
        key = tuple(int(x) for x in idx.split("."))
        n = by_key.get(key)
        if n is None:
            continue
        lb = labels(n)
        depth = num(row.get(QUEUE_COLS["depth"]))
        if depth is not None:
            out.append(("cbqos_queue_depth", depth, lb))
        pk = num(row.get(QUEUE_COLS["discard_pkts"]))
        counters[(idx, "q_discard")] = pk
        d = _delta(prev, (idx, "q_discard"), pk, elapsed)
        if d is not None:
            out.append(("cbqos_queue_drops", d, lb))
    for idx, row in police.items():
        key = tuple(int(x) for x in idx.split("."))
        n = by_key.get(key)
        if n is None:
            continue
        lb = labels(n)
        for name, col in POLICE_COLS.items():
            val = num(row.get(col))
            if val is not None:
                out.append((f"cbqos_police_{name}", val, lb))
    return out, counters


async def read_structure(snmp) -> list[dict] | None:
    policies = await walk_table(snmp, SERVICE_POLICY, (3, 4))
    if not policies:
        return None
    objects = await walk_table(snmp, OBJECTS, (2, 3, 4))
    pm = await walk_table(snmp, POLICYMAP_CFG, (1,))
    cmc = await walk_table(snmp, CLASSMAP_CFG, (1, 3))
    qc = await walk_table(snmp, QUEUEING_CFG, (1, 2))
    names = {int(k): text(v.get(1)) for k, v in (await walk_table(snmp, IF_NAME.rsplit(".", 1)[0], (1,))).items()
             if k.isdigit()}
    speed = {int(k): num(v.get(15)) for k, v in
             (await walk_table(snmp, IF_HIGH_SPEED.rsplit(".", 1)[0], (15,))).items() if k.isdigit()}
    return build_tree(policies, objects, pm, cmc, qc, names, speed)


async def read_stats(snmp) -> tuple[dict, dict, dict]:
    cm = await walk_table(snmp, CM_STATS, tuple(CM_COLS.values()))
    q = await walk_table(snmp, QUEUE_STATS, tuple(QUEUE_COLS.values()))
    p = await walk_table(snmp, POLICE_STATS, tuple(POLICE_COLS.values()))
    return cm, q, p

"""Traffic per interface, device, group, branch and location (RFP #17).

Throughput of a set of devices is the per-bucket SUM of their interfaces'
average bit rates. min and max are then taken over those summed buckets:
summing each interface's own peak would claim every peak happened at the
same moment.

Which interfaces count: every one except loopback, null and virtual ones
(SVIs, tunnels, bridges, bundles). Bundles are left out because their
member ports are already counted; counting both would double the figure.
An optional name filter ("Gi*,Te*") narrows it further. SNMP interface
counters only -- flow data (NetFlow/sFlow) is a separate RFP question.
"""
from __future__ import annotations

import fnmatch
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.metrics.query import tier_state
from app.metrics.tiers import ORIGIN, TIER_5M, TIER_BY_KEY

TRAFFIC = ("if_in_bps", "if_out_bps")

# Case-insensitive. The first group is matched at the start of the name
# (Linux, network OS naming); the second anywhere in it, for Windows, whose
# agents report every filter driver bound to a NIC as an interface of its
# own ("...-QoS Packet Scheduler-0000") carrying the same octets again.
EXCLUDED_INTERFACE_PATTERN = (
    r"^(lo(\d|$)|loopback|null|nu\d|virbr|docker|veth|br-|bridge|vlan|vl\d|cni|flannel|cali|"
    r"kube|weave|vxlan|tunnel|tun\d|tap\d|gre|ipip|sit\d|dummy|port-?channel|po\d|bond|team|ae\d|"
    r"irb|bvi|vif|vmnet|vethernet|isatap|teredo|6to4|wg\d|tailscale|zt)"
    r"|(virtual|miniport|pseudo|kernel debug|ip-https|ras async|6to4|teredo|loopback|npcap|"
    r"filter-\d{4}$|scheduler-\d{4}$|-\d{4}$)"
)
_EXCLUDED = re.compile(EXCLUDED_INTERFACE_PATTERN, re.IGNORECASE)


def counts_as_traffic(name: str | None, include: list[str] | None = None) -> bool:
    if not name or _EXCLUDED.search(name.strip()):
        return False
    if include:
        low = name.lower()
        return any(fnmatch.fnmatchcase(low, p.lower()) for p in include)
    return True


def include_patterns(raw: str | None) -> list[str] | None:
    pats = [p.strip() for p in (raw or "").split(",") if p.strip()]
    return pats[:20] or None


def _include_regex(pats: list[str] | None) -> str | None:
    if not pats:
        return None
    return "^(" + "|".join(fnmatch.translate(p.lower()).replace(r"\Z", "$").replace("(?s:", "(?:")
                           for p in pats) + ")"


def p95(values: list[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * 0.95
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def stats(values: list[float]) -> dict:
    if not values:
        return {"avg": None, "min": None, "max": None, "p95": None}
    return {"avg": sum(values) / len(values), "min": min(values), "max": max(values), "p95": p95(values)}


# ── SQL ─────────────────────────────────────────────────────────────────────

def _source(tier_table: str, with_tail: bool) -> str:
    cols = "bucket, device_id, metric_name, label_hash, labels, samples, avg, min, max"
    sql = f"""
        SELECT {cols} FROM {tier_table}
        WHERE bucket >= :start AND bucket < :split
          AND metric_name = ANY(CAST(:metrics AS text[])) AND device_id = ANY(CAST(:device_ids AS integer[]))
    """
    if with_tail:
        sql += f"""
        UNION ALL
        SELECT {cols} FROM {TIER_5M.table}
        WHERE bucket >= :split AND bucket < :end
          AND metric_name = ANY(CAST(:metrics AS text[])) AND device_id = ANY(CAST(:device_ids AS integer[]))
        """
    return sql


_IFACE_FILTER = """
    labels->>'interface' IS NOT NULL
    AND labels->>'interface' !~* :excluded
    AND (CAST(:include AS text) IS NULL OR lower(labels->>'interface') ~ CAST(:include AS text))
"""


def device_buckets_sql(tier_table: str, with_tail: bool) -> str:
    """Per (bucket, device, metric): the sum over counted interfaces of each
    interface's average in that bucket."""
    return f"""
        WITH src AS ({_source(tier_table, with_tail)}),
        per_iface AS (
            SELECT date_bin(CAST(:width AS interval), bucket, CAST(:origin AS timestamptz)) AS b,
                   device_id, metric_name, label_hash,
                   sum(avg * samples) / NULLIF(sum(samples), 0) AS v
            FROM src WHERE {_IFACE_FILTER}
            GROUP BY 1, 2, 3, 4
        )
        SELECT b, device_id, metric_name, sum(v) FROM per_iface GROUP BY 1, 2, 3
    """


def interface_stats_sql(tier_table: str, with_tail: bool) -> str:
    return f"""
        WITH src AS ({_source(tier_table, with_tail)})
        SELECT device_id, label_hash, metric_name,
               (array_agg(labels->>'interface'))[1] AS iface,
               sum(avg * samples) / NULLIF(sum(samples), 0) AS avg,
               min(min) AS min, max(max) AS max,
               percentile_cont(0.95) WITHIN GROUP (ORDER BY avg) AS p95
        FROM src WHERE {_IFACE_FILTER}
        GROUP BY 1, 2, 3
    """


async def _params(db: AsyncSession, tier: str, start: datetime, end: datetime,
                  device_ids, include) -> tuple[dict, bool, str]:
    t = TIER_BY_KEY[tier]
    state = await tier_state(db)
    done = state.get(tier) or start
    split = min(max(done, start), end)
    with_tail = t.key != TIER_5M.key and split < end
    return ({
        "start": start, "end": end, "split": split, "width": t.width, "origin": ORIGIN,
        "metrics": list(TRAFFIC), "device_ids": sorted(device_ids),
        "excluded": EXCLUDED_INTERFACE_PATTERN, "include": _include_regex(include),
    }, with_tail, t.table)


async def device_buckets(db: AsyncSession, tier: str, start: datetime, end: datetime,
                         device_ids, include=None) -> dict[int, dict[str, dict[datetime, float]]]:
    """{device_id: {metric: {bucket: summed bit/s}}}"""
    if not device_ids:
        return {}
    params, with_tail, table = await _params(db, tier, start, end, device_ids, include)
    out: dict = defaultdict(lambda: defaultdict(dict))
    for b, dev, metric, v in (await db.execute(text(device_buckets_sql(table, with_tail)), params)).all():
        if v is not None:
            out[dev][metric][b] = float(v)
    return out


async def interface_stats(db: AsyncSession, tier: str, start: datetime, end: datetime,
                          device_ids, include=None) -> list[dict]:
    if not device_ids:
        return []
    params, with_tail, table = await _params(db, tier, start, end, device_ids, include)
    rows = (await db.execute(text(interface_stats_sql(table, with_tail)), params)).all()
    by_iface: dict = {}
    for dev, lh, metric, iface, avg, mn, mx, p in rows:
        d = by_iface.setdefault((dev, lh), {"device_id": dev, "interface": iface})
        prefix = "in" if metric == "if_in_bps" else "out"
        d.update({f"{prefix}_avg": avg, f"{prefix}_min": mn, f"{prefix}_max": mx, f"{prefix}_p95": p})
    return list(by_iface.values())


def summed(buckets_by_device: dict, device_ids) -> dict[str, dict[datetime, float]]:
    """Add the given devices' series together, bucket by bucket."""
    total: dict[str, dict[datetime, float]] = {m: defaultdict(float) for m in TRAFFIC}
    for dev in device_ids:
        for metric, series in buckets_by_device.get(dev, {}).items():
            for b, v in series.items():
                total[metric][b] += v
    return {m: dict(v) for m, v in total.items()}


def summarise(series: dict[str, dict[datetime, float]]) -> dict:
    out = {}
    for metric, prefix in (("if_in_bps", "in"), ("if_out_bps", "out")):
        for k, v in stats(list(series.get(metric, {}).values())).items():
            out[f"{prefix}_{k}"] = v
    return out


# ── Scopes ──────────────────────────────────────────────────────────────────

@dataclass
class Scope:
    key: str
    label: str
    device_ids: set[int]


def normalise_location(value: str | None) -> str | None:
    v = " ".join((value or "").split()).casefold()
    return v or None


async def group_scopes(db: AsyncSession, visible: set[int] | None) -> list[Scope]:
    from app.core.access import load_membership
    from app.models.subnet_group import SubnetGroup
    names = dict((await db.execute(select(SubnetGroup.id, SubnetGroup.name))).all())
    members = await load_membership(db)
    out = []
    for gid, name in names.items():
        ids = set(members.get(gid, set()))
        if visible is not None:
            ids &= visible
        out.append(Scope(f"group:{gid}", name, ids))
    return out


async def branch_scopes(db: AsyncSession, group_id: int, visible: set[int] | None) -> list[Scope]:
    from app.core.access import branch_device_ids, load_membership
    from app.models.subnet_group import SubnetBranch
    members = (await load_membership(db)).get(group_id, set())
    branches = (await db.execute(
        select(SubnetBranch).where(SubnetBranch.group_id == group_id))).scalars().all()
    by_id = {b.id: b for b in branches}

    def path(b) -> str:
        parts, seen = [], set()
        while b is not None and b.id not in seen:
            seen.add(b.id)
            parts.append(b.name)
            b = by_id.get(b.parent_id)
        return " / ".join(reversed(parts))

    out = []
    for b in branches:
        ids = (await branch_device_ids(db, group_id, b.id)) & members
        if visible is not None:
            ids &= visible
        out.append(Scope(f"branch:{b.id}", path(b), ids))
    return sorted(out, key=lambda s: s.label.lower())


async def location_scopes(db: AsyncSession, visible: set[int] | None) -> list[Scope]:
    from app.models.device import Device
    rows = (await db.execute(select(Device.id, Device.location))).all()
    found: dict[str, Scope] = {}
    for dev_id, loc in rows:
        key = normalise_location(loc)
        if key is None or (visible is not None and dev_id not in visible):
            continue
        scope = found.setdefault(key, Scope(f"location:{key}", " ".join(loc.split()), set()))
        scope.device_ids.add(dev_id)
    return sorted(found.values(), key=lambda s: s.label.lower())

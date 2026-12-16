"""Which poller polls which device (Task 10.1), and who watched it (availability).

Ownership comes from rules: a device rule beats a subnet rule (longest
prefix first), which beats a subnet-group rule; lower `priority` breaks
ties. No rule means the central poller.

Effective poller: the owner while it is healthy. When it is not, work moves
along its failover path -- to its parent (regional, then central), to a
named node, or nowhere ("none": the devices wait, unobserved, for the node
to come back). OT edges never fail over: nothing on this side of a diode
can reach their devices, so a device with zone "ot" is only ever polled by
an OT edge, and one with no OT edge assigned is polled by nobody.

`chain` is every poller that may have been watching a device -- its owner
and everything on its failover path -- and is what availability unions
observation windows over.
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

CENTRAL = None  # node id of the central poller everywhere in this package


@dataclass(frozen=True)
class NodeInfo:
    id: int
    name: str
    role: str
    parent_id: int | None
    enabled: bool
    failover_mode: str
    failover_node_id: int | None
    failover_after_seconds: int
    last_heartbeat_at: datetime | None


@dataclass(frozen=True)
class Rule:
    node_id: int
    scope_type: str
    scope_value: str
    priority: int = 100


@dataclass
class Placement:
    owner: int | None            # CENTRAL or a node id
    effective: int | None        # who should poll it now (CENTRAL, node id)
    chain: tuple                 # nodes that may have watched it, CENTRAL as None
    polled: bool = True          # False: nobody can poll it right now
    reason: str = "default"      # device | subnet | group | default | ot-unassigned
    failed_over: bool = False


def healthy(node: NodeInfo, now: datetime) -> bool:
    if not node.enabled or node.last_heartbeat_at is None:
        return False
    return now - node.last_heartbeat_at <= timedelta(seconds=node.failover_after_seconds or 120)


def _network(value: str):
    try:
        return ipaddress.ip_network(value, strict=False)
    except ValueError:
        return None


def owner_of(dev_id: int, ip: str | None, group_id: int | None, rules: list[Rule],
             nodes: dict[int, NodeInfo]) -> tuple[int | None, str]:
    by_device = [r for r in rules if r.scope_type == "device" and r.scope_value == str(dev_id)]
    if by_device:
        return min(by_device, key=lambda r: r.priority).node_id, "device"
    try:
        addr = ipaddress.ip_address(ip) if ip else None
    except ValueError:
        addr = None
    if addr is not None:
        hits = []
        for r in rules:
            if r.scope_type != "subnet":
                continue
            net = _network(r.scope_value)
            if net is not None and net.version == addr.version and addr in net:
                hits.append((-net.prefixlen, r.priority, r.node_id))
        if hits:
            return min(hits)[2], "subnet"
    if group_id is not None:
        by_group = [r for r in rules if r.scope_type == "group" and r.scope_value == str(group_id)]
        if by_group:
            return min(by_group, key=lambda r: r.priority).node_id, "group"
    return CENTRAL, "default"


def _next(node: NodeInfo):
    """Where a node's work goes when it fails; False when it goes nowhere."""
    if node.role == "ot_edge" or node.failover_mode == "none":
        return False
    return node.failover_node_id if node.failover_mode == "node" else node.parent_id


def failover_path(owner: int | None, nodes: dict[int, NodeInfo]) -> tuple:
    """Every poller that could be watching a device, whatever their health now.

    Availability unions observation windows over this: last Tuesday the
    owner may have been down and its parent polling, and that time was
    observed even though the owner is healthy today.
    """
    path: list = []
    current, seen = owner, set()
    while True:
        if current is CENTRAL:
            path.append(CENTRAL)
            return tuple(path)
        node = nodes.get(current)
        if node is None or current in seen:
            # A deleted or cyclic failover target: work falls back to central.
            path.append(CENTRAL)
            return tuple(path)
        seen.add(current)
        path.append(current)
        nxt = _next(node)
        if nxt is False:
            return tuple(path)
        current = nxt


def place(owner: int | None, nodes: dict[int, NodeInfo], now: datetime) -> tuple:
    """(effective, chain, polled, failed_over) for a device owned by `owner`."""
    chain = failover_path(owner, nodes)
    for hop in chain:
        if hop is CENTRAL:
            return CENTRAL, chain, True, owner is not CENTRAL
        if healthy(nodes[hop], now):
            return hop, chain, True, hop != owner
    # The end of the path is a node that is down and hands its work to nobody
    # ("none", or an OT edge): the devices wait for it, unpolled.
    return chain[-1], chain, False, chain[-1] != owner


async def load(session):
    from app.core.access import load_membership
    from app.models.device import Device
    from app.models.poller_node import PollerAssignment, PollerNode

    nodes = {n.id: NodeInfo(
        id=n.id, name=n.name, role=n.role, parent_id=n.parent_id, enabled=bool(n.enabled),
        failover_mode=n.failover_mode or "parent", failover_node_id=n.failover_node_id,
        failover_after_seconds=n.failover_after_seconds or 120,
        last_heartbeat_at=n.last_heartbeat_at,
    ) for n in (await session.execute(select(PollerNode))).scalars()}
    rules = [Rule(node_id=a.node_id, scope_type=a.scope_type, scope_value=a.scope_value,
                  priority=a.priority if a.priority is not None else 100)
             for a in (await session.execute(select(PollerAssignment))).scalars()]
    devices = (await session.execute(select(Device.id, Device.ip_address, Device.zone))).all()
    membership = await load_membership(session) if any(r.scope_type == "group" for r in rules) else {}
    return nodes, rules, devices, membership


def resolve(nodes, rules, devices, membership, now: datetime) -> dict[int, Placement]:
    group_of = {d: g for g, members in membership.items() for d in members}
    out: dict[int, Placement] = {}
    for dev_id, ip, zone in devices:
        owner, reason = owner_of(dev_id, ip, group_of.get(dev_id), rules, nodes)
        if zone == "ot" and (owner is CENTRAL or nodes[owner].role != "ot_edge"):
            out[dev_id] = Placement(owner=None, effective=None, chain=(), polled=False,
                                    reason="ot-unassigned")
            continue
        if zone != "ot" and owner is not CENTRAL and nodes[owner].role == "ot_edge":
            # An OT edge only polls OT devices: the rule is ignored for IT ones.
            owner, reason = CENTRAL, "default"
        effective, chain, polled, failed = place(owner, nodes, now)
        out[dev_id] = Placement(owner=owner, effective=effective, chain=chain, polled=polled,
                                reason=reason, failed_over=failed)
    return out


async def placements(session, now: datetime | None = None) -> dict[int, Placement]:
    now = now or datetime.now(timezone.utc)
    return resolve(*(await load(session)), now)


async def central_devices(session, now: datetime | None = None) -> set[int] | None:
    """Device ids the central poller should poll; None when no node exists (all)."""
    nodes, rules, devices, membership = await load(session)
    if not nodes and not any(z == "ot" for _, _, z in devices):
        return None
    placed = resolve(nodes, rules, devices, membership, now or datetime.now(timezone.utc))
    return {d for d, p in placed.items() if p.effective is CENTRAL and p.polled}


async def node_devices(session, node_id: int, now: datetime | None = None) -> set[int]:
    placed = await placements(session, now)
    return {d for d, p in placed.items() if p.effective == node_id and p.polled}


async def allowed_for_node(session, node_id: int) -> set[int]:
    """Devices a node may report on: those whose chain includes it.

    Wider than what it polls right now, so data buffered before a failover
    is still accepted when the node catches up.
    """
    placed = await placements(session)
    return {d for d, p in placed.items() if node_id in p.chain}

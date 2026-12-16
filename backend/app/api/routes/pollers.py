"""Remote and regional pollers (Task 10.1).

Two routers:

* `/collect/*` -- called by poller nodes, authenticated as nodes (token or
  mTLS, see app/pollers/auth.py), never by people.
* `/pollers/*` -- the UI: nodes, their assignments, health and failover.
  Changing anything is admin-only; reading is open to operators and
  auditors, who need to see which poller watches a device.

There is no licence step anywhere: a node is a row, and adding one is the
same as adding any other configuration.
"""
from __future__ import annotations

import gzip
import hashlib
import ipaddress
import json
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import ACTION_ROLES, require_role
from app.core.access import allowed_device_ids
from app.core.database import get_db
from app.models.availability import PollerRun
from app.models.device import Device
from app.models.poller_node import (
    AUTH_MODES, FAILOVER_MODES, NODE_ROLES, SCOPE_TYPES, CollectBatch, PollerAssignment,
    PollerNode,
)
from app.models.user import User
from app.pollers import assign, auth, ingest

collect_router = APIRouter(prefix="/collect", tags=["collect"])
router = APIRouter(prefix="/pollers", tags=["pollers"])

ADMIN = require_role(["admin"])
READ = require_role(ACTION_ROLES)

LEASE_SECONDS = 90
MAX_BATCH_BYTES = 64 * 1024 * 1024
MAX_INFLATED_BYTES = 256 * 1024 * 1024
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
CENTRAL_STALE_SECONDS = 180


def _now():
    return datetime.now(timezone.utc)


def _iso(v):
    return v.isoformat() if v else None


def _peer(request: Request) -> str | None:
    from app.core.config import settings
    return audit.client_ip(request, settings.trusted_proxies_set)


# ── node-facing ─────────────────────────────────────────────────────────────

class HeartbeatIn(BaseModel):
    instance_id: str = Field(min_length=8, max_length=64)
    version: str | None = Field(default=None, max_length=32)
    runs: list[dict] = Field(default_factory=list, max_length=50)
    stats: dict = Field(default_factory=dict)


def _lease_conflict(node: PollerNode, instance_id: str, now: datetime) -> bool:
    return bool(node.instance_id and node.instance_id != instance_id
                and node.lease_expires_at and node.lease_expires_at > now)


def _assignment_hash(ids: set[int], node: PollerNode) -> str:
    raw = f"{node.config_version}:" + ",".join(str(i) for i in sorted(ids))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


@collect_router.post("/heartbeat")
async def heartbeat(body: HeartbeatIn, request: Request, db: AsyncSession = Depends(get_db)):
    """Health, the per-node lock and observation windows, in one call.

    The lock is a lease: the first instance to heartbeat holds the node for
    LEASE_SECONDS and renews it with every heartbeat. A second instance
    configured with the same node (a cloned VM, a forgotten old host) is
    refused until the lease lapses, so two pollers never report the same
    devices.
    """
    node = await auth.authenticate(request, db)
    via = await auth.check_via(request, db, node)
    now = _now()
    if _lease_conflict(node, body.instance_id, now):
        stats = dict(node.stats or {})
        stats["lease_conflicts"] = int(stats.get("lease_conflicts") or 0) + 1
        stats["last_conflict"] = {"instance_id": body.instance_id[:64], "at": now.isoformat(),
                                  "address": _peer(request)}
        node.stats = stats
        await db.commit()
        raise HTTPException(409, "Another instance holds this poller node; it is released "
                                 f"{LEASE_SECONDS}s after that instance stops")
    node.instance_id = body.instance_id
    node.lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
    node.last_heartbeat_at = now
    node.last_address = (_peer(request) or "")[:64] or None
    node.version = body.version
    keep = {k: v for k, v in (node.stats or {}).items() if k in ("lease_conflicts", "last_conflict")}
    node.stats = {**keep, **{k: v for k, v in body.stats.items() if isinstance(k, str)}, "via": via}
    await ingest.upsert_runs(db, node.id, body.runs)
    ids = await assign.node_devices(db, node.id, now)
    await db.commit()
    return {"lease": "ok", "lease_expires_at": node.lease_expires_at.isoformat(),
            "server_time": now.isoformat(), "devices": len(ids),
            "assignment": _assignment_hash(ids, node)}


@collect_router.get("/config")
async def config(request: Request, instance_id: str = Query(..., min_length=8, max_length=64),
                 db: AsyncSession = Depends(get_db)):
    """What this node polls: devices, credentials, policies, profiles, maintenance."""
    from app.pollers.snapshot import build_for_node
    node = await auth.authenticate(request, db)
    await auth.check_via(request, db, node)
    if node.role == "ot_edge":
        raise HTTPException(403, "An OT edge is configured by a signed bundle, never online")
    if _lease_conflict(node, instance_id, _now()):
        raise HTTPException(409, "Another instance holds this poller node")
    cfg = await build_for_node(node)
    ids = {d["id"] for d in cfg["devices"]}
    cfg["assignment"] = _assignment_hash(ids, node)
    return cfg


async def _read_body(request: Request) -> dict:
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BATCH_BYTES:
            raise HTTPException(413, "Batch too large")
    data = bytes(raw)
    if (request.headers.get("content-encoding") or "").lower() == "gzip":
        try:
            d = gzip.GzipFile(fileobj=__import__("io").BytesIO(data))
            data = d.read(MAX_INFLATED_BYTES + 1)
        except OSError:
            raise HTTPException(400, "Body is not valid gzip")
        if len(data) > MAX_INFLATED_BYTES:
            raise HTTPException(413, "Batch too large")
    try:
        return json.loads(data)
    except ValueError:
        raise HTTPException(400, "Body is not valid JSON")


@collect_router.post("/batch")
async def batch(request: Request, db: AsyncSession = Depends(get_db)):
    """Store a batch for the central poller to apply. Idempotent per batch_id."""
    node = await auth.authenticate(request, db)
    via = await auth.check_via(request, db, node)
    if node.role == "ot_edge":
        raise HTTPException(403, "An OT edge sends one-way through the diode receiver")
    body = await _read_body(request)
    if body.get("node") not in (None, node.name):
        raise HTTPException(403, "The batch names a different node")
    try:
        created = await ingest.store_batch(db, node.id, body, source="https", via=via)
    except ValueError as e:
        raise HTTPException(422, str(e))
    await db.commit()
    return {"status": "stored" if created else "duplicate", "batch_id": body["batch_id"]}


# ── people-facing ───────────────────────────────────────────────────────────

class NodeIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    role: str = "remote"
    parent_id: int | None = None
    description: str | None = Field(default=None, max_length=2000)
    enabled: bool = True
    auth_mode: str = "token"
    cert_cn: str | None = Field(default=None, max_length=255)
    failover_mode: str = "parent"
    failover_node_id: int | None = None
    failover_after_seconds: int = Field(default=120, ge=60, le=86400)
    ot_transport: str | None = None


class NodePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    parent_id: int | None = None
    description: str | None = Field(default=None, max_length=2000)
    enabled: bool | None = None
    auth_mode: str | None = None
    cert_cn: str | None = Field(default=None, max_length=255)
    failover_mode: str | None = None
    failover_node_id: int | None = None
    failover_after_seconds: int | None = Field(default=None, ge=60, le=86400)
    ot_transport: str | None = None


def node_status(n: PollerNode, now: datetime) -> str:
    if not n.enabled:
        return "disabled"
    if n.last_heartbeat_at is None:
        return "never"
    info = assign.NodeInfo(id=n.id, name=n.name, role=n.role, parent_id=n.parent_id,
                           enabled=True, failover_mode=n.failover_mode,
                           failover_node_id=n.failover_node_id,
                           failover_after_seconds=n.failover_after_seconds,
                           last_heartbeat_at=n.last_heartbeat_at)
    return "healthy" if assign.healthy(info, now) else "stale"


def node_out(n: PollerNode, now: datetime, counts: dict | None = None, names: dict | None = None,
             pending: int = 0) -> dict:
    counts = counts or {}
    names = names or {}
    return {
        "id": n.id, "name": n.name, "role": n.role, "parent_id": n.parent_id,
        "parent": names.get(n.parent_id) if n.parent_id else "central",
        "description": n.description, "enabled": n.enabled, "auth_mode": n.auth_mode,
        "token_prefix": n.token_prefix, "has_token": bool(n.token_hash), "cert_cn": n.cert_cn,
        "failover_mode": n.failover_mode, "failover_node_id": n.failover_node_id,
        "failover_node": names.get(n.failover_node_id) if n.failover_node_id else None,
        "failover_after_seconds": n.failover_after_seconds,
        "status": node_status(n, now),
        "transport": "one-way (unacknowledged)" if n.role == "ot_edge" else "https",
        "instance_id": n.instance_id, "lease_expires_at": _iso(n.lease_expires_at),
        "last_heartbeat_at": _iso(n.last_heartbeat_at), "last_batch_at": _iso(n.last_batch_at),
        "last_address": n.last_address, "version": n.version, "stats": n.stats or {},
        "ot_transport": n.ot_transport, "ot_bundle_serial": n.ot_bundle_serial,
        "ot_state": (n.ot_state or {}) if n.role == "ot_edge" else None,
        "devices_owned": counts.get(("owner", n.id), 0),
        "devices_polling": counts.get(("effective", n.id), 0),
        "pending_batches": pending,
        "created_at": _iso(n.created_at),
    }


async def _validate_node(db, data: dict, node: PollerNode | None) -> None:
    role = data.get("role", node.role if node else "remote")
    if role not in NODE_ROLES:
        raise HTTPException(422, f"role must be one of {', '.join(NODE_ROLES)}")
    if "name" in data and data["name"] is not None:
        data["name"] = data["name"].strip().lower()
        if not NAME_RE.match(data["name"]):
            raise HTTPException(422, "Name: lower-case letters, digits and '-', up to 64")
    if data.get("auth_mode") is not None and data["auth_mode"] not in AUTH_MODES:
        raise HTTPException(422, f"auth_mode must be one of {', '.join(AUTH_MODES)}")
    if data.get("failover_mode") is not None and data["failover_mode"] not in FAILOVER_MODES:
        raise HTTPException(422, f"failover_mode must be one of {', '.join(FAILOVER_MODES)}")
    auth_mode = data.get("auth_mode") or (node.auth_mode if node else "token")
    cert_cn = data.get("cert_cn", node.cert_cn if node else None)
    if auth_mode in ("mtls", "both") and not cert_cn:
        raise HTTPException(422, "Mutual TLS needs the client certificate's CN")
    if role == "ot_edge":
        if data.get("parent_id") is not None:
            raise HTTPException(422, "An OT edge reports straight to the central receiver")
        transport = data.get("ot_transport") or (node.ot_transport if node else None) or "udp"
        if transport not in ("udp", "file"):
            raise HTTPException(422, "ot_transport must be udp or file")
        data["ot_transport"] = transport
        data["failover_mode"] = "none"
    elif data.get("ot_transport"):
        raise HTTPException(422, "Only an OT edge has a diode transport")
    for key in ("parent_id", "failover_node_id"):
        target_id = data.get(key)
        if target_id is None:
            continue
        target = await db.get(PollerNode, target_id)
        if target is None:
            raise HTTPException(422, f"{key}: no such poller node")
        if node is not None and target.id == node.id:
            raise HTTPException(422, f"{key}: a node cannot point at itself")
        if key == "parent_id" and target.role != "regional":
            raise HTTPException(422, "A node's upstream must be a regional poller (or central)")
        if target.role == "ot_edge":
            raise HTTPException(422, "Work cannot fail over to an OT edge")
    if node is not None and data.get("parent_id") is not None:
        # No loops in the upstream chain.
        current, seen = data["parent_id"], set()
        while current is not None and current not in seen:
            if current == node.id:
                raise HTTPException(422, "That upstream would create a loop")
            seen.add(current)
            parent = await db.get(PollerNode, current)
            current = parent.parent_id if parent else None


async def _counts(db) -> dict:
    placed = await assign.placements(db)
    counts: dict = {}
    for p in placed.values():
        if p.owner is not None:
            counts[("owner", p.owner)] = counts.get(("owner", p.owner), 0) + 1
        if p.polled:
            counts[("effective", p.effective)] = counts.get(("effective", p.effective), 0) + 1
    return counts


async def _pending(db) -> dict:
    return dict((await db.execute(
        select(CollectBatch.node_id, func.count()).where(CollectBatch.processed_at.is_(None))
        .group_by(CollectBatch.node_id))).all())


@router.get("/nodes")
async def list_nodes(db: AsyncSession = Depends(get_db), user: User = Depends(READ)):
    now = _now()
    nodes = (await db.execute(select(PollerNode).order_by(PollerNode.name))).scalars().all()
    names = {n.id: n.name for n in nodes}
    counts, pending = await _counts(db), await _pending(db)
    return [node_out(n, now, counts, names, pending.get(n.id, 0)) for n in nodes]


async def _get(db, node_id: int) -> PollerNode:
    n = await db.get(PollerNode, node_id)
    if n is None:
        raise HTTPException(404, "Poller node not found")
    return n


@router.post("/nodes", status_code=201)
async def create_node(body: NodeIn, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    data = body.model_dump()
    await _validate_node(db, data, None)
    if (await db.execute(select(PollerNode.id).where(PollerNode.name == data["name"]))).first():
        raise HTTPException(409, "A poller node with that name exists")
    token = None
    node = PollerNode(**data)
    if data["auth_mode"] in ("token", "both"):
        token, node.token_hash, node.token_prefix = auth.new_token()
    db.add(node)
    await db.flush()
    if node.role == "ot_edge":
        # The receiver's HMAC key; exported only inside the signed bundle.
        import base64
        import secrets as _s

        from app.core.security import encrypt_value
        node.ot_key_enc = encrypt_value(base64.b64encode(_s.token_bytes(32)).decode())
    await db.commit()
    await db.refresh(node)
    return {"node": node_out(node, _now()), "token": token}


@router.put("/nodes/{node_id}")
async def update_node(node_id: int, body: NodePatch, db: AsyncSession = Depends(get_db),
                      user: User = Depends(ADMIN)):
    node = await _get(db, node_id)
    data = body.model_dump(exclude_unset=True)
    await _validate_node(db, {**data, "role": node.role}, node)
    if "name" in data and data["name"] != node.name and (await db.execute(
            select(PollerNode.id).where(PollerNode.name == data["name"]))).first():
        raise HTTPException(409, "A poller node with that name exists")
    for k, v in data.items():
        setattr(node, k, v)
    if node.auth_mode == "mtls":
        node.token_hash = node.token_prefix = None
    node.config_version = (node.config_version or 1) + 1
    await db.commit()
    await db.refresh(node)
    return node_out(node, _now())


@router.delete("/nodes/{node_id}", status_code=204)
async def delete_node(node_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    node = await _get(db, node_id)
    await db.delete(node)
    await db.commit()


@router.post("/nodes/{node_id}/rotate-token")
async def rotate_token(node_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    """A new token, shown once. The old one stops working at once."""
    node = await _get(db, node_id)
    if node.auth_mode == "mtls":
        raise HTTPException(422, "This node authenticates with a certificate only")
    token, node.token_hash, node.token_prefix = auth.new_token()
    await audit.record(db, "poller_node.rotate_token", object_type="poller_node",
                       object_id=str(node.id), object_label=node.name,
                       detail={"token_prefix": node.token_prefix})
    await db.commit()
    return {"token": token, "token_prefix": node.token_prefix}


@router.post("/nodes/{node_id}/release-lease")
async def release_lease(node_id: int, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    """Let a replacement host take the node over before the lease runs out."""
    node = await _get(db, node_id)
    previous = node.instance_id
    node.instance_id = None
    node.lease_expires_at = None
    await audit.record(db, "poller_node.release_lease", object_type="poller_node",
                       object_id=str(node.id), object_label=node.name,
                       detail={"previous_instance": previous})
    await db.commit()
    return {"released": previous is not None}


@router.get("/nodes/{node_id}/batches")
async def node_batches(node_id: int, limit: int = Query(50, ge=1, le=500),
                       db: AsyncSession = Depends(get_db), user: User = Depends(READ)):
    await _get(db, node_id)
    rows = (await db.execute(select(CollectBatch).where(CollectBatch.node_id == node_id)
                             .order_by(CollectBatch.id.desc()).limit(limit))).scalars().all()
    return [{"id": b.id, "batch_id": b.batch_id, "via": b.via, "source": b.source,
             "received_at": _iso(b.received_at), "items": b.item_count,
             "processed_at": _iso(b.processed_at), "rejected": b.rejected, "error": b.error}
            for b in rows]


@router.get("/nodes/{node_id}/runs")
async def node_runs(node_id: int, limit: int = Query(50, ge=1, le=500),
                    db: AsyncSession = Depends(get_db), user: User = Depends(READ)):
    await _get(db, node_id)
    rows = (await db.execute(select(PollerRun).where(PollerRun.node_id == node_id)
                             .order_by(PollerRun.started_at.desc()).limit(limit))).scalars().all()
    return [{"run_key": r.run_key, "started_at": _iso(r.started_at),
             "last_seen_at": _iso(r.last_seen_at), "cycles": r.cycles} for r in rows]


# assignments

class AssignmentIn(BaseModel):
    node_id: int
    scope_type: str
    scope_value: str = Field(min_length=1, max_length=64)
    priority: int = Field(default=100, ge=0, le=10000)


async def _validate_assignment(db, data: dict) -> None:
    from app.models.subnet_group import SubnetGroup
    if data["scope_type"] not in SCOPE_TYPES:
        raise HTTPException(422, f"scope_type must be one of {', '.join(SCOPE_TYPES)}")
    if await db.get(PollerNode, data["node_id"]) is None:
        raise HTTPException(422, "No such poller node")
    v = data["scope_value"].strip()
    if data["scope_type"] == "subnet":
        try:
            v = str(ipaddress.ip_network(v, strict=False))
        except ValueError:
            raise HTTPException(422, "Not a subnet in CIDR form")
    else:
        if not v.isdigit():
            raise HTTPException(422, "Give the id")
        model = Device if data["scope_type"] == "device" else SubnetGroup
        if await db.get(model, int(v)) is None:
            raise HTTPException(422, f"No such {data['scope_type']}")
    data["scope_value"] = v


def _assignment_out(a: PollerAssignment, names: dict) -> dict:
    return {"id": a.id, "node_id": a.node_id, "node": names.get(a.node_id),
            "scope_type": a.scope_type, "scope_value": a.scope_value, "priority": a.priority,
            "created_at": _iso(a.created_at)}


async def _names(db) -> dict:
    return dict((await db.execute(select(PollerNode.id, PollerNode.name))).all())


@router.get("/assignments")
async def list_assignments(db: AsyncSession = Depends(get_db), user: User = Depends(READ)):
    names = await _names(db)
    rows = (await db.execute(select(PollerAssignment).order_by(
        PollerAssignment.scope_type, PollerAssignment.priority, PollerAssignment.id))).scalars()
    return [_assignment_out(a, names) for a in rows]


async def _bump(db, *node_ids) -> None:
    for nid in {n for n in node_ids if n}:
        n = await db.get(PollerNode, nid)
        if n is not None:
            n.config_version = (n.config_version or 1) + 1


async def _publish_replan() -> None:
    """Tell the central poller to re-plan now rather than at its next check."""
    try:
        import redis.asyncio as aioredis

        from app.core.config import settings
        r = aioredis.from_url(settings.REDIS_URL)
        await r.publish("polling_config", json.dumps({"type": "config"}))
        await r.aclose()
    except Exception:
        pass


@router.post("/assignments", status_code=201)
async def create_assignment(body: AssignmentIn, db: AsyncSession = Depends(get_db),
                            user: User = Depends(ADMIN)):
    data = body.model_dump()
    await _validate_assignment(db, data)
    if (await db.execute(select(PollerAssignment.id).where(
            PollerAssignment.scope_type == data["scope_type"],
            PollerAssignment.scope_value == data["scope_value"]))).first():
        raise HTTPException(409, "That scope is already assigned to a poller")
    a = PollerAssignment(**data)
    db.add(a)
    await _bump(db, a.node_id)
    await db.commit()
    await db.refresh(a)
    await _publish_replan()
    return _assignment_out(a, await _names(db))


@router.put("/assignments/{aid}")
async def update_assignment(aid: int, body: AssignmentIn, db: AsyncSession = Depends(get_db),
                            user: User = Depends(ADMIN)):
    a = await db.get(PollerAssignment, aid)
    if a is None:
        raise HTTPException(404, "Assignment not found")
    data = body.model_dump()
    await _validate_assignment(db, data)
    clash = (await db.execute(select(PollerAssignment.id).where(
        PollerAssignment.scope_type == data["scope_type"],
        PollerAssignment.scope_value == data["scope_value"], PollerAssignment.id != aid))).first()
    if clash:
        raise HTTPException(409, "That scope is already assigned to a poller")
    old_node = a.node_id
    for k, v in data.items():
        setattr(a, k, v)
    await _bump(db, old_node, a.node_id)
    await db.commit()
    await _publish_replan()
    return _assignment_out(a, await _names(db))


@router.delete("/assignments/{aid}", status_code=204)
async def delete_assignment(aid: int, db: AsyncSession = Depends(get_db), user: User = Depends(ADMIN)):
    a = await db.get(PollerAssignment, aid)
    if a is None:
        raise HTTPException(404, "Assignment not found")
    await _bump(db, a.node_id)
    await db.delete(a)
    await db.commit()
    await _publish_replan()


# overview and device placement

async def central_status(db, now: datetime) -> dict:
    last = (await db.execute(select(func.max(PollerRun.last_seen_at))
                             .where(PollerRun.node_id.is_(None)))).scalar_one_or_none()
    status = "never" if last is None else (
        "healthy" if (now - last).total_seconds() <= CENTRAL_STALE_SECONDS else "stale")
    return {"name": "central", "role": "central", "status": status, "last_heartbeat_at": _iso(last)}


@router.get("/overview")
async def overview(db: AsyncSession = Depends(get_db), user: User = Depends(READ)):
    now = _now()
    nodes = (await db.execute(select(PollerNode).order_by(PollerNode.name))).scalars().all()
    names = {n.id: n.name for n in nodes}
    placed = await assign.placements(db, now)
    pending = await _pending(db)
    counts: dict = {}
    for p in placed.values():
        if p.owner is not None:
            counts[("owner", p.owner)] = counts.get(("owner", p.owner), 0) + 1
        if p.polled:
            counts[("effective", p.effective)] = counts.get(("effective", p.effective), 0) + 1
    out_nodes = [node_out(n, now, counts, names, pending.get(n.id, 0)) for n in nodes]
    by_parent: dict = {}
    for n in out_nodes:
        if n["role"] != "ot_edge":
            by_parent.setdefault(n["parent_id"], []).append(n["id"])

    def tree(parent):
        return [{"id": i, "name": names[i], "children": tree(i)} for i in by_parent.get(parent, [])]

    central = await central_status(db, now)
    central["devices_polling"] = counts.get(("effective", None), 0)
    return {
        "central": central,
        "nodes": out_nodes,
        "tree": {"name": "central", "children": tree(None)},
        "ot_edges": [n["id"] for n in out_nodes if n["role"] == "ot_edge"],
        "totals": {
            "devices": len(placed),
            "remote": sum(1 for p in placed.values() if p.owner is not None),
            "failed_over": sum(1 for p in placed.values() if p.failed_over and p.polled),
            "unpolled": sum(1 for p in placed.values() if not p.polled and p.reason != "ot-unassigned"),
            "ot_unassigned": sum(1 for p in placed.values() if p.reason == "ot-unassigned"),
            "pending_batches": sum(pending.values()),
        },
    }


@router.get("/devices")
async def placement_devices(
    node: str | None = Query(None, description="central, a node id, or omitted for all"),
    state: str | None = Query(None, pattern="^(failed_over|unpolled|ot_unassigned|remote)$"),
    q: str | None = Query(None, max_length=100),
    limit: int = Query(200, ge=1, le=2000),
    db: AsyncSession = Depends(get_db), user: User = Depends(READ),
):
    now = _now()
    placed = await assign.placements(db, now)
    allowed = await allowed_device_ids(db, user)
    names = await _names(db)
    ids = [d for d in placed if allowed is None or d in allowed]
    if node == "central":
        ids = [d for d in ids if placed[d].effective is None and placed[d].polled]
    elif node:
        try:
            nid = int(node)
        except ValueError:
            raise HTTPException(422, "node must be 'central' or a node id")
        ids = [d for d in ids if nid in (placed[d].owner, placed[d].effective)]
    if state == "failed_over":
        ids = [d for d in ids if placed[d].failed_over and placed[d].polled]
    elif state == "unpolled":
        ids = [d for d in ids if not placed[d].polled and placed[d].reason != "ot-unassigned"]
    elif state == "ot_unassigned":
        ids = [d for d in ids if placed[d].reason == "ot-unassigned"]
    elif state == "remote":
        ids = [d for d in ids if placed[d].owner is not None]
    stmt = select(Device.id, Device.ip_address, Device.hostname, Device.display_name,
                  Device.status, Device.zone).where(Device.id.in_(ids or [-1])).order_by(Device.id)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(Device.ip_address.ilike(like) | Device.hostname.ilike(like)
                          | Device.display_name.ilike(like))
    rows = (await db.execute(stmt.limit(limit))).all()

    def nm(v):
        return "central" if v is None else names.get(v)
    return {"total": len(ids), "items": [{
        "id": r.id, "name": (r.display_name or r.hostname or r.ip_address), "ip_address": r.ip_address,
        "status": r.status, "zone": r.zone,
        "owner": nm(placed[r.id].owner) if placed[r.id].reason != "ot-unassigned" else None,
        "effective": nm(placed[r.id].effective) if placed[r.id].polled else None,
        "reason": placed[r.id].reason, "failed_over": placed[r.id].failed_over,
        "polled": placed[r.id].polled,
    } for r in rows]}


@router.get("/device/{device_id}")
async def device_placement(device_id: int, db: AsyncSession = Depends(get_db),
                           user: User = Depends(READ)):
    from app.core.access import ensure_device_access
    await ensure_device_access(db, user, device_id)
    placed = (await assign.placements(db)).get(device_id)
    if placed is None:
        raise HTTPException(404, "Device not found")
    names = await _names(db)

    def nm(v):
        return "central" if v is None else names.get(v)
    return {"device_id": device_id, "owner": nm(placed.owner), "effective": nm(placed.effective),
            "reason": placed.reason, "failed_over": placed.failed_over, "polled": placed.polled,
            "chain": [nm(c) for c in placed.chain]}

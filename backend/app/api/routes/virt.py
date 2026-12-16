"""Virtualisation: hypervisor connections and the cluster -> host -> VM tree
(Task 8.3, RFP #41)."""
from __future__ import annotations

import ipaddress
import re
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.api.deps import OPERATIONS_ROLES, get_current_user, require_role
from app.core.access import allowed_device_ids, ensure_device_access
from app.core.database import get_db
from app.models.credential import Credential
from app.models.virt import Cluster, HypervisorHost, VirtConnection, VirtualMachine
from app.models.user import User
from app.virt import service
from app.virt.base import ConnectorError

router = APIRouter(prefix="/virt", tags=["virtualization"])
device_router = APIRouter(tags=["virtualization"])
ADMIN = require_role(["admin"])

# Which per-connection options each platform accepts.
OPTION_KEYS = {"hyperv": {"jea_endpoint"}}
_ENDPOINT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

_HOST = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?"
                   r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)*$")


def _valid_address(v: str) -> str:
    v = (v or "").strip()
    try:
        return str(ipaddress.ip_address(v))
    except ValueError:
        pass
    if not _HOST.match(v):
        raise ValueError("Give a host name or IP address only (no scheme, port or path)")
    return v.lower()


class ConnectionIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    platform: str = Field(..., pattern=f"^({'|'.join(service.PLATFORMS)})$")
    address: str = Field(..., max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    credential_id: int
    verify_tls: bool = True
    enabled: bool = True
    interval_seconds: int = Field(300, ge=60, le=86400)
    # Per-platform options; only Hyper-V has any (its JEA endpoint name).
    options: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _options(self):
        allowed = OPTION_KEYS.get(self.platform, set())
        unknown = set(self.options) - allowed
        if unknown:
            raise ValueError(f"Unknown option(s) for {self.platform}: {', '.join(sorted(unknown))}")
        clean = {}
        endpoint = str(self.options.get("jea_endpoint") or "").strip()
        if endpoint:
            if not _ENDPOINT.match(endpoint):
                raise ValueError("JEA endpoint: letters, digits, '.', '_' or '-', up to 64 characters")
            clean["jea_endpoint"] = endpoint
        self.options = clean
        return self

    @field_validator("address")
    @classmethod
    def _addr(cls, v):
        return _valid_address(v)

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("A name is required")
        return v


def _conn_out(c: VirtConnection, cred_name: str | None = None) -> dict:
    return {"id": c.id, "name": c.name, "platform": c.platform, "address": c.address,
            "port": c.port, "credential_id": c.credential_id, "credential_name": cred_name,
            "verify_tls": c.verify_tls, "enabled": c.enabled,
            "interval_seconds": c.interval_seconds, "options": c.options or {},
            "last_poll_at": c.last_poll_at,
            "last_ok": c.last_ok, "last_error": c.last_error, "counts": c.counts or {},
            "auth_failures": service.auth_failures(c), "polling_paused": service.polling_paused(c),
            "created_at": c.created_at}


async def _check_credential(db, body: ConnectionIn):
    cred = await db.get(Credential, body.credential_id)
    if cred is None:
        raise HTTPException(422, "Credential not found")
    want = service.CREDENTIAL_TYPES[body.platform]
    if cred.type != want:
        raise HTTPException(422, f"A {body.platform} connection needs a credential of type {want}")


async def _get_conn(db, conn_id: int) -> VirtConnection:
    c = await db.get(VirtConnection, conn_id)
    if c is None:
        raise HTTPException(404, "Connection not found")
    return c


@router.get("/connections")
async def list_connections(db: AsyncSession = Depends(get_db),
                           user: User = Depends(get_current_user)):
    rows = (await db.execute(select(VirtConnection, Credential.name)
                             .join(Credential, Credential.id == VirtConnection.credential_id, isouter=True)
                             .order_by(VirtConnection.name))).all()
    return [_conn_out(c, n) for c, n in rows]


@router.post("/connections", status_code=201)
async def create_connection(body: ConnectionIn, db: AsyncSession = Depends(get_db),
                            user: User = Depends(ADMIN)):
    await _check_credential(db, body)
    if (await db.execute(select(VirtConnection.id).where(
            func.lower(VirtConnection.name) == body.name.lower()))).first():
        raise HTTPException(409, "A connection with this name already exists")
    c = VirtConnection(**body.model_dump(), created_by=user.id)
    db.add(c)
    await db.commit()
    await db.refresh(c)
    return _conn_out(c)


@router.put("/connections/{conn_id}")
async def update_connection(conn_id: int, body: ConnectionIn, db: AsyncSession = Depends(get_db),
                            user: User = Depends(ADMIN)):
    c = await _get_conn(db, conn_id)
    await _check_credential(db, body)
    if (await db.execute(select(VirtConnection.id).where(
            func.lower(VirtConnection.name) == body.name.lower(),
            VirtConnection.id != conn_id))).first():
        raise HTTPException(409, "A connection with this name already exists")
    if body.platform != c.platform:
        raise HTTPException(422, "The platform of a connection cannot change; create a new one")
    for k, v in body.model_dump().items():
        setattr(c, k, v)
    # Editing is how an administrator fixes a refused login: poll again.
    service.clear_auth_failures(c)
    await db.commit()
    await db.refresh(c)
    return _conn_out(c)


@router.delete("/connections/{conn_id}", status_code=204)
async def delete_connection(conn_id: int, db: AsyncSession = Depends(get_db),
                            user: User = Depends(ADMIN)):
    c = await _get_conn(db, conn_id)
    await db.delete(c)
    await db.commit()


@router.post("/connections/{conn_id}/test")
async def test_connection(conn_id: int, db: AsyncSession = Depends(get_db),
                          user: User = Depends(ADMIN)):
    """Connect and count what is there, storing nothing."""
    c = await _get_conn(db, conn_id)
    try:
        inv = await service.collect(db, c)
        result = {"ok": True, **inv.counts()}
        # A working login lifts a back-off pause.
        service.clear_auth_failures(c)
    except ConnectorError as e:
        result = {"ok": False, "error": str(e)}
    except Exception as e:
        result = {"ok": False, "error": f"Internal error ({type(e).__name__})"}
    await audit.record(db, "virt.connection.test", object_type="virt_connection",
                       object_id=str(c.id), object_label=c.name,
                       detail={"platform": c.platform, "address": c.address, **result})
    await db.commit()
    return result


@router.post("/connections/{conn_id}/poll")
async def poll_connection(conn_id: int, db: AsyncSession = Depends(get_db),
                          user: User = Depends(require_role(OPERATIONS_ROLES))):
    if user.restricted:
        raise HTTPException(403, "Polling a whole virtual estate needs unrestricted device access")
    c = await _get_conn(db, conn_id)
    name, platform, address = c.name, c.platform, c.address
    result = await service.poll_connection(db, c)
    await audit.record(db, "virt.connection.poll", object_type="virt_connection",
                       object_id=str(conn_id), object_label=name,
                       detail={"platform": platform, "address": address, **result})
    await db.commit()
    return result


def _host_out(h: HypervisorHost) -> dict:
    return {"id": h.id, "external_id": h.external_id, "name": h.name, "address": h.address,
            "device_id": h.device_id, "cluster_id": h.cluster_id, "state": h.state,
            "power_state": h.power_state, "version": h.version, "cpu_cores": h.cpu_cores,
            "cpu_mhz": h.cpu_mhz, "cpu_pct": h.cpu_pct, "memory_bytes": h.memory_bytes,
            "memory_pct": h.memory_pct, "detail": h.detail or {}, "last_seen": h.last_seen}


def _vm_out(v: VirtualMachine) -> dict:
    return {"id": v.id, "external_id": v.external_id, "name": v.name, "host_id": v.host_id,
            "device_id": v.device_id, "power_state": v.power_state, "guest_os": v.guest_os,
            "ip_addresses": v.ip_addresses or [], "vcpus": v.vcpus,
            "memory_bytes": v.memory_bytes, "disk_bytes": v.disk_bytes, "cpu_pct": v.cpu_pct,
            "memory_pct": v.memory_pct, "last_seen": v.last_seen,
            # "vm" or "container" where the platform tells them apart (Proxmox).
            "kind": (v.detail or {}).get("kind"),
            # Kept from an earlier poll because its host could not be read.
            "stale": bool((v.detail or {}).get("stale"))}


def _cluster_out(c: Cluster) -> dict:
    return {"id": c.id, "external_id": c.external_id, "name": c.name, "rollup": c.rollup or {},
            "last_seen": c.last_seen}


@router.get("/tree")
async def tree(q: str | None = Query(None, max_length=100),
               power_state: str | None = Query(None, pattern="^(on|off|suspended|unknown)$"),
               db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    scope = await allowed_device_ids(db, user)
    conns = (await db.execute(select(VirtConnection).order_by(VirtConnection.name))).scalars().all()
    clusters = (await db.execute(select(Cluster).order_by(Cluster.name))).scalars().all()
    hosts = (await db.execute(select(HypervisorHost).order_by(HypervisorHost.name))).scalars().all()
    vms = (await db.execute(select(VirtualMachine).order_by(VirtualMachine.name))).scalars().all()

    def visible(row) -> bool:
        return scope is None or (row.device_id is not None and row.device_id in scope)
    needle = (q or "").strip().lower()

    def vm_match(v) -> bool:
        if power_state and v.power_state != power_state:
            return False
        if needle and needle not in v.name.lower() and not any(needle in ip for ip in v.ip_addresses or []):
            return False
        return visible(v)

    vms_by_host: dict = defaultdict(list)
    orphans: dict = defaultdict(list)
    for v in vms:
        if vm_match(v):
            (vms_by_host[v.host_id] if v.host_id else orphans[v.connection_id]).append(_vm_out(v))
    hosts_by_cluster: dict = defaultdict(list)
    loose_hosts: dict = defaultdict(list)
    for h in hosts:
        hv = _host_out(h) | {"vms": vms_by_host.get(h.id, [])}
        host_hit = not needle or needle in h.name.lower() or needle in (h.address or "")
        if not (hv["vms"] or (host_hit and not power_state and visible(h))):
            continue
        (hosts_by_cluster[h.cluster_id] if h.cluster_id else loose_hosts[h.connection_id]).append(hv)
    out = []
    for c in conns:
        cl = [_cluster_out(k) | {"hosts": hosts_by_cluster.get(k.id, [])}
              for k in clusters if k.connection_id == c.id]
        cl = [k for k in cl if k["hosts"] or (scope is None and not needle and not power_state)]
        item = {"id": c.id, "name": c.name, "platform": c.platform, "address": c.address,
                "last_poll_at": c.last_poll_at, "last_ok": c.last_ok, "last_error": c.last_error,
                "counts": c.counts or {}, "clusters": cl, "hosts": loose_hosts.get(c.id, []),
                "vms": orphans.get(c.id, [])}
        if scope is not None and not (cl or item["hosts"] or item["vms"]):
            continue
        out.append(item)
    return out


@router.get("/summary")
async def summary(db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)):
    scope = await allowed_device_ids(db, user)
    conns = {c.id: c for c in (await db.execute(select(VirtConnection))).scalars()}
    hosts = [h for h in (await db.execute(select(HypervisorHost))).scalars()
             if scope is None or h.device_id in scope]
    vms = [v for v in (await db.execute(select(VirtualMachine))).scalars()
           if scope is None or v.device_id in scope]
    by_platform: dict = defaultdict(lambda: {"connections": 0, "clusters": 0, "hosts": 0,
                                             "vms": 0, "vms_on": 0})
    for c in conns.values():
        by_platform[c.platform]["connections"] += 1
    if scope is None:
        for cl in (await db.execute(select(Cluster))).scalars():
            if cl.connection_id in conns:
                by_platform[conns[cl.connection_id].platform]["clusters"] += 1
    for h in hosts:
        by_platform[conns[h.connection_id].platform]["hosts"] += 1
    for v in vms:
        p = by_platform[conns[v.connection_id].platform]
        p["vms"] += 1
        p["vms_on"] += 1 if v.power_state == "on" else 0

    def top(key):
        ranked = [h for h in hosts if getattr(h, key) is not None]
        return [_host_out(h) for h in sorted(ranked, key=lambda h: -getattr(h, key))[:10]]
    return {"connections": len(conns), "failing_connections": sum(1 for c in conns.values() if c.last_ok is False),
            "hosts": len(hosts), "vms": len(vms),
            "vms_on": sum(1 for v in vms if v.power_state == "on"),
            "vms_off": sum(1 for v in vms if v.power_state == "off"),
            "by_platform": by_platform, "top_cpu": top("cpu_pct"), "top_memory": top("memory_pct")}


@device_router.get("/devices/{device_id}/virtual")
async def device_virtual(device_id: int, db: AsyncSession = Depends(get_db),
                         user: User = Depends(get_current_user)):
    await ensure_device_access(db, user, device_id)
    host = (await db.execute(select(HypervisorHost).where(HypervisorHost.device_id == device_id)
                             .limit(1))).scalar_one_or_none()
    if host is not None:
        vms = (await db.execute(select(VirtualMachine).where(VirtualMachine.host_id == host.id)
                                .order_by(VirtualMachine.name))).scalars().all()
        cl = await db.get(Cluster, host.cluster_id) if host.cluster_id else None
        conn = await db.get(VirtConnection, host.connection_id)
        return {"role": "host", "host": _host_out(host), "vms": [_vm_out(v) for v in vms],
                "cluster": _cluster_out(cl) if cl else None,
                "platform": conn.platform if conn else None}
    vm = (await db.execute(select(VirtualMachine).where(VirtualMachine.device_id == device_id)
                           .limit(1))).scalar_one_or_none()
    if vm is not None:
        host = await db.get(HypervisorHost, vm.host_id) if vm.host_id else None
        cl = await db.get(Cluster, host.cluster_id) if host and host.cluster_id else None
        conn = await db.get(VirtConnection, vm.connection_id)
        return {"role": "vm", "vm": _vm_out(vm), "host": _host_out(host) if host else None,
                "cluster": _cluster_out(cl) if cl else None,
                "platform": conn.platform if conn else None}
    return {"role": None}

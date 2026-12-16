"""Polling virtual estates and storing the cluster -> host -> VM tree (Task 8.3).

`poll_connection` reads one connection through its platform connector and
replaces that connection's rows; `run_due` is what the topology worker
calls every tick. Hosts and VMs are tied to inventory devices by IP address,
and only those linked devices get metric rows (`hv_*`, `vm_*`), because
metrics are keyed by device.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, insert, select

from app import audit
from app.collection.snmp_helpers import _m
from app.core.security import decrypt_value
from app.models.credential import Credential
from app.models.device import Device
from app.models.metric import Metric
from app.models.virt import Cluster, HypervisorHost, VirtConnection, VirtualMachine
from app.virt import load_connectors
from app.virt.base import AuthError, ConnectorError, Endpoint, Inventory

log = logging.getLogger("nms.virt")

CREDENTIAL_TYPES = {"vmware": "vcenter", "nutanix": "prism", "xen": "xapi", "kvm": "ssh",
                    "proxmox": "proxmox", "hyperv": "winrm"}
PLATFORMS = tuple(CREDENTIAL_TYPES)
CONCURRENCY = 4
POLL_TIMEOUT = 180
# Consecutive refused logins after which automatic polling stops, so a wrong
# or expired password cannot lock the account. Editing the connection or a
# successful test or poll starts it again. Kept in `counts`, which every
# successful poll replaces.
AUTH_BACKOFF = 3


def auth_failures(conn: VirtConnection) -> int:
    try:
        return int((conn.counts or {}).get("auth_failures") or 0)
    except (TypeError, ValueError):
        return 0


def polling_paused(conn: VirtConnection) -> bool:
    return auth_failures(conn) >= AUTH_BACKOFF


def clear_auth_failures(conn: VirtConnection) -> None:
    if auth_failures(conn):
        conn.counts = {k: v for k, v in (conn.counts or {}).items() if k != "auth_failures"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def endpoint_and_secret(db, conn: VirtConnection) -> tuple[Endpoint, str]:
    cred = await db.get(Credential, conn.credential_id)
    if cred is None:
        raise ConnectorError("The connection's credential no longer exists")
    want = CREDENTIAL_TYPES.get(conn.platform)
    if cred.type != want:
        raise ConnectorError(f"A {conn.platform} connection needs a credential of type {want}")
    try:
        secret = decrypt_value(cred.password) if cred.password else ""
    except Exception:
        raise ConnectorError("The credential's password could not be decrypted") from None
    return Endpoint(address=conn.address, port=conn.port, username=cred.username,
                    verify_tls=bool(conn.verify_tls), options=dict(conn.options or {})), secret


async def collect(db, conn: VirtConnection) -> Inventory:
    connectors = load_connectors()
    connector = connectors.get(conn.platform)
    if connector is None:
        raise ConnectorError(f"Unknown platform {conn.platform!r}")
    ep, secret = await endpoint_and_secret(db, conn)
    try:
        return await asyncio.wait_for(connector.collect(ep, secret), POLL_TIMEOUT)
    except asyncio.TimeoutError:
        raise ConnectorError(f"No answer within {POLL_TIMEOUT} s") from None


def _avg(values):
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def rollup(hosts: list[HypervisorHost], vms: list[VirtualMachine]) -> dict:
    cores = sum(h.cpu_cores or 0 for h in hosts)
    mem = sum(h.memory_bytes or 0 for h in hosts)
    vcpus = sum(v.vcpus or 0 for v in vms if v.power_state == "on")
    vmem = sum(v.memory_bytes or 0 for v in vms if v.power_state == "on")
    return {
        "hosts": len(hosts),
        "hosts_connected": sum(1 for h in hosts if (h.state or "connected") == "connected"),
        "vms": len(vms), "vms_on": sum(1 for v in vms if v.power_state == "on"),
        "vms_off": sum(1 for v in vms if v.power_state == "off"),
        "cpu_cores": cores or None, "memory_bytes": mem or None,
        "cpu_pct_avg": _avg(h.cpu_pct for h in hosts),
        "cpu_pct_max": max((h.cpu_pct for h in hosts if h.cpu_pct is not None), default=None),
        "memory_pct_avg": _avg(h.memory_pct for h in hosts),
        "memory_pct_max": max((h.memory_pct for h in hosts if h.memory_pct is not None), default=None),
        "vcpus_allocated": vcpus, "vm_memory_allocated_bytes": vmem,
        "vcpu_per_core": round(vcpus / cores, 2) if cores else None,
        "memory_overcommit": round(vmem / mem, 2) if mem else None,
    }


async def save(db, conn: VirtConnection, inv: Inventory, at: datetime) -> dict:
    """Replace this connection's tree with `inv`. Returns the counts."""
    cid = conn.id
    # Devices by address, for linking.
    addrs = {h.address for h in inv.hosts if h.address}
    for v in inv.vms:
        addrs.update(v.ip_addresses)
    dev_by_ip = {}
    if addrs:
        dev_by_ip = {ip: i for i, ip in (await db.execute(
            select(Device.id, Device.ip_address).where(Device.ip_address.in_(list(addrs)))))}

    clusters = {c.external_id: c for c in (await db.execute(
        select(Cluster).where(Cluster.connection_id == cid))).scalars()}
    for c in inv.clusters:
        row = clusters.get(c.external_id)
        if row is None:
            row = Cluster(connection_id=cid, external_id=c.external_id[:160], name=c.name[:255])
            db.add(row)
            clusters[c.external_id] = row
        row.name, row.last_seen = c.name[:255], at
        row.rollup = {**(row.rollup or {}), "detail": c.detail}
    keep = {c.external_id for c in inv.clusters}
    for ext, row in list(clusters.items()):
        if ext not in keep:
            await db.delete(row)
            del clusters[ext]
    await db.flush()

    hosts = {h.external_id: h for h in (await db.execute(
        select(HypervisorHost).where(HypervisorHost.connection_id == cid))).scalars()}
    for h in inv.hosts:
        row = hosts.get(h.external_id)
        if row is None:
            row = HypervisorHost(connection_id=cid, external_id=h.external_id[:160], name=h.name[:255])
            db.add(row)
            hosts[h.external_id] = row
        cl = clusters.get(h.cluster_external_id) if h.cluster_external_id else None
        row.cluster_id = cl.id if cl else None
        row.name = h.name[:255]
        row.address = (h.address or None) and h.address[:64]
        row.device_id = dev_by_ip.get(h.address) if h.address else None
        for k in ("state", "power_state"):
            setattr(row, k, (getattr(h, k) or None) and str(getattr(h, k))[:24 if k == "state" else 16])
        row.version = (h.version or None) and h.version[:160]
        row.cpu_cores, row.cpu_mhz, row.cpu_pct = h.cpu_cores, h.cpu_mhz, h.cpu_pct
        row.memory_bytes, row.memory_pct = h.memory_bytes, h.memory_pct
        row.detail, row.last_seen = h.detail or {}, at
    keep = {h.external_id for h in inv.hosts}
    for ext, row in list(hosts.items()):
        if ext not in keep:
            await db.delete(row)
            del hosts[ext]
    await db.flush()

    vms = {v.external_id: v for v in (await db.execute(
        select(VirtualMachine).where(VirtualMachine.connection_id == cid))).scalars()}
    for v in inv.vms:
        row = vms.get(v.external_id)
        if row is None:
            row = VirtualMachine(connection_id=cid, external_id=v.external_id[:160], name=v.name[:255])
            db.add(row)
            vms[v.external_id] = row
        host = hosts.get(v.host_external_id) if v.host_external_id else None
        row.host_id = host.id if host else None
        row.name = v.name[:255]
        row.power_state = v.power_state
        row.guest_os = (v.guest_os or None) and v.guest_os[:160]
        row.ip_addresses = list(v.ip_addresses)[:32]
        row.device_id = next((dev_by_ip[ip] for ip in v.ip_addresses if ip in dev_by_ip), None)
        row.vcpus, row.memory_bytes, row.disk_bytes = v.vcpus, v.memory_bytes, v.disk_bytes
        row.cpu_pct, row.memory_pct = v.cpu_pct, v.memory_pct
        row.detail, row.last_seen = v.detail or {}, at
    keep = {v.external_id for v in inv.vms}
    # A host that is listed but could not be read (a cluster node that is
    # down) has not lost its VMs: keep them as last known, state unknown.
    stale_hosts = {hosts[e].id for e in inv.unreachable_hosts if e in hosts}
    for ext, row in list(vms.items()):
        if ext not in keep:
            if row.host_id is not None and row.host_id in stale_hosts:
                row.power_state, row.cpu_pct, row.memory_pct = "unknown", None, None
                row.detail = {**(row.detail or {}), "stale": True}
                continue
            await db.delete(row)
            del vms[ext]
    await db.flush()

    # Cluster rollups.
    for cl in clusters.values():
        ch = [h for h in hosts.values() if h.cluster_id == cl.id]
        ids = {h.id for h in ch}
        cv = [v for v in vms.values() if v.host_id in ids]
        cl.rollup = {**rollup(ch, cv), "detail": (cl.rollup or {}).get("detail") or {}}

    # Metrics for hosts and VMs that are inventory devices.
    rows = []
    for h in hosts.values():
        if h.device_id:
            running = sum(1 for v in vms.values() if v.host_id == h.id and v.power_state == "on")
            for name, val in (("hv_cpu_pct", h.cpu_pct), ("hv_mem_pct", h.memory_pct),
                              ("hv_vms_running", running)):
                if val is not None:
                    rows.append(_m(at, h.device_id, name, float(val)))
    for v in vms.values():
        if v.device_id:
            for name, val in (("vm_cpu_pct", v.cpu_pct), ("vm_mem_pct", v.memory_pct)):
                if val is not None:
                    rows.append(_m(at, v.device_id, name, float(val)))
    if rows:
        try:
            async with db.begin_nested():
                await db.execute(insert(Metric), rows)
        except Exception as e:
            log.warning("virt: metric insert failed for connection %s: %r", cid, e)

    counts = {**inv.counts(), "hosts_linked": sum(1 for h in hosts.values() if h.device_id),
              "vms_linked": sum(1 for v in vms.values() if v.device_id)}
    return counts


async def poll_connection(db, conn: VirtConnection) -> dict:
    """Poll and store; records the outcome on the connection. Commits."""
    at = _now()
    # Read before anything can expire the instance: after a rollback an
    # attribute access would lazy-load, which async sessions cannot do.
    conn_id = conn.id
    try:
        inv = await collect(db, conn)
        counts = await save(db, conn, inv, at)
        conn.last_ok, conn.last_error, conn.counts = True, None, counts
        result = {"ok": True, **counts}
    except AuthError as e:
        await db.rollback()
        conn = await db.get(VirtConnection, conn_id)
        failures = auth_failures(conn) + 1
        conn.counts = {**(conn.counts or {}), "auth_failures": failures}
        conn.last_ok, conn.last_error = False, str(e)[:1000]
        result = {"ok": False, "error": str(e)}
        if failures >= AUTH_BACKOFF:
            result["polling_paused"] = True
            if failures == AUTH_BACKOFF:
                log.warning("virt: connection %s paused after %d refused logins", conn_id, failures)
    except ConnectorError as e:
        await db.rollback()
        conn = await db.get(VirtConnection, conn_id)
        conn.last_ok, conn.last_error = False, str(e)[:1000]
        result = {"ok": False, "error": str(e)}
    except Exception as e:
        log.exception("virt: polling connection %s failed", conn_id)
        await db.rollback()
        conn = await db.get(VirtConnection, conn_id)
        conn.last_ok, conn.last_error = False, f"Internal error ({type(e).__name__})"
        result = {"ok": False, "error": conn.last_error}
    conn.last_poll_at = at
    await db.commit()
    return result


async def run_due() -> dict:
    """Poll every enabled connection whose interval has passed. Never raises."""
    from app.core.database import AsyncSessionLocal
    summary = {"polled": 0, "ok": 0, "failed": 0}
    try:
        with audit.use_actor(audit.system_actor("virt")):
            async with AsyncSessionLocal() as db:
                now = _now()
                due = [c.id for c in (await db.execute(
                    select(VirtConnection).where(VirtConnection.enabled.is_(True)))).scalars()
                       if not polling_paused(c)
                       and (c.last_poll_at is None
                            or now - c.last_poll_at >= timedelta(seconds=c.interval_seconds or 300))]
            sem = asyncio.Semaphore(CONCURRENCY)

            async def one(cid):
                async with sem:
                    async with AsyncSessionLocal() as db:
                        conn = await db.get(VirtConnection, cid)
                        if conn is None:
                            return None
                        return await poll_connection(db, conn)

            for res in await asyncio.gather(*(one(c) for c in due), return_exceptions=True):
                if res is None:
                    continue
                summary["polled"] += 1
                if isinstance(res, dict) and res.get("ok"):
                    summary["ok"] += 1
                else:
                    summary["failed"] += 1
    except Exception:
        log.exception("virt: run_due failed")
    return summary

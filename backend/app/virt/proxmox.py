"""Proxmox VE through its REST API (`/api2/json`) with an API token.

Read only: every call is a GET, and the token should carry the built-in
PVEAuditor role. One `/cluster/resources` call gives nodes, QEMU virtual
machines and LXC containers with their CPU and memory; guest IP addresses
need one call per running guest (the QEMU guest agent, or the container's
interface list) and are skipped quietly when they are not available.

The credential's user name holds the token ID (`user@realm!tokenname`) and
its password the token secret. A standalone node has no cluster entry, so
it is stored as a host with no cluster, like KVM.
"""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import quote

from app.core import http_client
from app.virt import base
from app.virt.base import (
    AuthError, ClusterInfo, ConnectorError, Endpoint, HostInfo, Inventory, VmInfo,
)

API = "/api2/json"
GUEST_CONCURRENCY = 8
TOKEN_ID = re.compile(r"^[^@\s!=]+@[^!\s=]+![A-Za-z][A-Za-z0-9._-]*$")
# Proxmox `ostype` values, for VMs whose guest agent cannot say more.
OSTYPES = {
    "l26": "Linux", "l24": "Linux 2.4", "win11": "Windows 11 / Server 2022+",
    "win10": "Windows 10 / Server 2016-2019", "win8": "Windows 8 / Server 2012",
    "win7": "Windows 7 / Server 2008 R2", "w2k8": "Windows Vista / Server 2008",
    "wvista": "Windows Vista", "w2k3": "Windows Server 2003", "wxp": "Windows XP",
    "w2k": "Windows 2000", "solaris": "Solaris", "other": "Other",
}
KINDS = {"qemu": "vm", "lxc": "container"}


def _ratio_pct(used, total) -> float | None:
    try:
        u, t = float(used), float(total)
    except (TypeError, ValueError):
        return None
    return base.pct(u / t * 100.0) if t > 0 else None


def _cpu_pct(fraction) -> float | None:
    try:
        return base.pct(float(fraction) * 100.0)
    except (TypeError, ValueError):
        return None


def _power(status) -> str:
    s = str(status or "").lower()
    if s == "running":
        return "on"
    if s == "stopped":
        return "off"
    return base.power(s)


def agent_ips(data) -> list[str]:
    """QEMU guest agent `network-get-interfaces` → addresses."""
    result = data.get("result") if isinstance(data, dict) else data
    out = []
    for nic in result if isinstance(result, list) else []:
        for a in nic.get("ip-addresses") or []:
            ip = base.usable_ip(a.get("ip-address"))
            if ip and ip not in out:
                out.append(ip)
    return out


def lxc_ips(data) -> list[str]:
    """LXC `interfaces` → addresses (`inet` / `inet6` carry a prefix)."""
    out = []
    for nic in data if isinstance(data, list) else []:
        for key in ("inet", "inet6"):
            ip = base.usable_ip(nic.get(key))
            if ip and ip not in out:
                out.append(ip)
    return out


class ProxmoxConnector:
    platform = "proxmox"
    credential_type = "proxmox"
    default_port = 8006

    async def _get(self, url: str, path: str, auth: str, verify: bool, optional: bool = False):
        status, _, body = await http_client.request(
            "GET", url + API + path, headers={"Authorization": auth, "Accept": "application/json"},
            verify=verify)
        if status == 401:
            raise AuthError("Proxmox refused the API token")
        if status != 200:
            if optional:
                return None
            if status == 403:
                raise ConnectorError(f"The API token may not read {path.split('?')[0]} "
                                     "(give it the PVEAuditor role on /)")
            raise ConnectorError(f"Proxmox {path.split('?')[0]} failed (HTTP {status})")
        data = json.loads(body or b"null")
        return data.get("data") if isinstance(data, dict) else None

    async def _guest(self, url, auth, verify, vm: VmInfo, sem) -> None:
        """Fill one guest's addresses and OS; never fails the poll."""
        kind, vmid, node = vm.detail["pve_type"], vm.detail["vmid"], quote(vm.detail["node"], safe="")
        async with sem:
            try:
                cfg = await self._get(url, f"/nodes/{node}/{kind}/{vmid}/config", auth, verify, True)
                if isinstance(cfg, dict) and cfg.get("ostype"):
                    os_type = str(cfg["ostype"])
                    vm.guest_os = OSTYPES.get(os_type, os_type.capitalize())[:160]
                if vm.power_state != "on":
                    return
                if kind == "qemu":
                    data = await self._get(url, f"/nodes/{node}/qemu/{vmid}/agent/network-get-interfaces",
                                           auth, verify, True)
                    vm.ip_addresses = agent_ips(data) if data is not None else []
                else:
                    data = await self._get(url, f"/nodes/{node}/lxc/{vmid}/interfaces", auth, verify, True)
                    vm.ip_addresses = lxc_ips(data) if data is not None else []
                vm.detail["ip_source"] = ("guest agent" if kind == "qemu" else "container") \
                    if data is not None else "unavailable"
            except AuthError:
                raise
            except (OSError, http_client.HttpError, ValueError, ConnectorError):
                vm.detail["ip_source"] = "unavailable"

    async def collect(self, conn: Endpoint, secret: str) -> Inventory:
        token_id = (conn.username or "").strip()
        if not TOKEN_ID.match(token_id):
            raise ConnectorError("The credential's user name must be a Proxmox token ID "
                                 "such as nms@pve!monitor")
        if not secret or any(c in secret for c in "\r\n"):
            raise ConnectorError("The credential has no usable token secret")
        url = base.base_url(conn, self.default_port)
        auth = f"PVEAPIToken={token_id}={secret}"
        verify = conn.verify_tls
        try:
            version = await self._get(url, "/version", auth, verify) or {}
            status = await self._get(url, "/cluster/status", auth, verify) or []
            resources = await self._get(url, "/cluster/resources", auth, verify) or []
        except (OSError, http_client.HttpError, ValueError) as e:
            raise ConnectorError(f"Cannot read Proxmox: {type(e).__name__}") from None

        pve = version.get("version") if isinstance(version, dict) else None
        inv = Inventory()
        cluster = next((s for s in status if isinstance(s, dict) and s.get("type") == "cluster"), None)
        cluster_id = str(cluster.get("name")) if cluster and cluster.get("name") else None
        if cluster_id:
            inv.clusters.append(ClusterInfo(external_id=cluster_id, name=cluster_id, detail={
                "quorate": bool(cluster.get("quorate")), "nodes": cluster.get("nodes"),
                "pve_version": pve}))
        node_ip = {s.get("name"): s.get("ip") for s in status
                   if isinstance(s, dict) and s.get("type") == "node"}

        for r in resources:
            if not isinstance(r, dict) or r.get("type") != "node" or not r.get("node"):
                continue
            online = r.get("status") == "online"
            inv.hosts.append(HostInfo(
                external_id=str(r["node"]), name=str(r["node"]), cluster_external_id=cluster_id,
                address=node_ip.get(r["node"]) or None,
                state="connected" if online else "disconnected",
                power_state="on" if online else "unknown",
                version=f"Proxmox VE {pve}" if pve else "Proxmox VE",
                cpu_cores=base.to_int(r.get("maxcpu")),
                cpu_pct=_cpu_pct(r.get("cpu")) if online else None,
                memory_bytes=base.to_int(r.get("maxmem")),
                memory_pct=_ratio_pct(r.get("mem"), r.get("maxmem")) if online else None,
                detail={"uptime_seconds": base.to_int(r.get("uptime")), "status": r.get("status")}))

        for r in resources:
            if not isinstance(r, dict) or r.get("type") not in KINDS or r.get("template"):
                continue
            vmid = base.to_int(r.get("vmid"))
            if vmid is None or not r.get("node"):
                continue
            kind = r["type"]
            power = _power(r.get("status"))
            running = power == "on"
            inv.vms.append(VmInfo(
                external_id=f"{kind}/{vmid}", name=str(r.get("name") or f"{kind} {vmid}"),
                host_external_id=str(r["node"]), power_state=power,
                vcpus=base.to_int(r.get("maxcpu")), memory_bytes=base.to_int(r.get("maxmem")),
                disk_bytes=base.to_int(r.get("maxdisk")),
                cpu_pct=_cpu_pct(r.get("cpu")) if running else None,
                memory_pct=_ratio_pct(r.get("mem"), r.get("maxmem")) if running else None,
                detail={"kind": KINDS[kind], "pve_type": kind, "vmid": vmid, "node": str(r["node"]),
                        "ha_state": r.get("hastate"), "tags": r.get("tags"), "pool": r.get("pool"),
                        "uptime_seconds": base.to_int(r.get("uptime"))}))

        sem = asyncio.Semaphore(GUEST_CONCURRENCY)
        await asyncio.gather(*(self._guest(url, auth, verify, v, sem) for v in inv.vms))
        return inv


base.register(ProxmoxConnector())

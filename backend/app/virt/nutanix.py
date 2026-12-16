"""Nutanix through the Prism Element v2.0 REST API (basic auth).

Host CPU and memory use come from each host's `stats` block, in parts per
million; VMs carry power state, vCPUs, memory and NIC addresses.
"""
from __future__ import annotations

import base64
import json

from app.core import http_client
from app.virt import base
from app.virt.base import AuthError, ClusterInfo, ConnectorError, Endpoint, HostInfo, Inventory, VmInfo

API = "/PrismGateway/services/rest/v2.0"


def _ppm(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return base.pct(f / 10000.0) if f >= 0 else None


class NutanixConnector:
    platform = "nutanix"
    credential_type = "prism"
    default_port = 9440

    async def _get(self, url, path, auth, verify):
        status, _, body = await http_client.request(
            "GET", url + API + path, headers={"Authorization": f"Basic {auth}",
                                              "Accept": "application/json"}, verify=verify)
        if status in (401, 403):
            raise AuthError("Prism refused the user name or password")
        if status != 200:
            raise ConnectorError(f"Prism {path.split('?')[0]} failed (HTTP {status})")
        data = json.loads(body or b"null") or {}
        return data.get("entities") or [] if isinstance(data, dict) else []

    async def collect(self, conn: Endpoint, secret: str) -> Inventory:
        url = base.base_url(conn, self.default_port)
        auth = base64.b64encode(f"{conn.username or ''}:{secret}".encode()).decode()
        try:
            clusters = await self._get(url, "/clusters", auth, conn.verify_tls)
            hosts = await self._get(url, "/hosts", auth, conn.verify_tls)
            vms = await self._get(url, "/vms?include_vm_nic_config=true&include_vm_disk_config=true",
                                  auth, conn.verify_tls)
        except (OSError, http_client.HttpError, ValueError) as e:
            raise ConnectorError(f"Cannot read Prism: {type(e).__name__}") from None
        inv = Inventory()
        for c in clusters:
            inv.clusters.append(ClusterInfo(
                external_id=str(c.get("uuid")), name=c.get("name") or str(c.get("uuid")),
                detail={k: c.get(k) for k in ("version", "num_nodes", "hypervisor_types")
                        if c.get(k) is not None}))
        only_cluster = inv.clusters[0].external_id if len(inv.clusters) == 1 else None
        for h in hosts:
            st = h.get("stats") or {}
            hz = h.get("cpu_frequency_in_hz")
            inv.hosts.append(HostInfo(
                external_id=str(h.get("uuid")), name=h.get("name") or str(h.get("uuid")),
                cluster_external_id=str(h["cluster_uuid"]) if h.get("cluster_uuid") else only_cluster,
                address=h.get("hypervisor_address") or h.get("service_vmexternal_ip"),
                state=(h.get("state") or "").lower() or None, power_state="on",
                version=h.get("hypervisor_full_name"),
                cpu_cores=base.to_int(h.get("num_cpu_cores")),
                cpu_mhz=float(hz) / 1e6 if hz else None,
                cpu_pct=_ppm(st.get("hypervisor_cpu_usage_ppm")),
                memory_bytes=base.to_int(h.get("memory_capacity_in_bytes")),
                memory_pct=_ppm(st.get("hypervisor_memory_usage_ppm")),
                detail={"model": h.get("block_model_name"), "serial": h.get("serial")}))
        for v in vms:
            ips = [n["ip_address"] for n in (v.get("vm_nics") or []) if n.get("ip_address")]
            disk = sum((d.get("size") or 0) for d in (v.get("vm_disk_info") or [])
                       if not d.get("is_cdrom"))
            mem = v.get("memory_mb")
            inv.vms.append(VmInfo(
                external_id=str(v.get("uuid")), name=v.get("name") or str(v.get("uuid")),
                host_external_id=str(v["host_uuid"]) if v.get("host_uuid") else None,
                power_state=base.power(v.get("power_state")), ip_addresses=ips,
                vcpus=(base.to_int(v.get("num_vcpus")) or 0) * (base.to_int(v.get("num_cores_per_vcpu")) or 1) or None,
                memory_bytes=int(mem) * 1024 * 1024 if mem is not None else None,
                disk_bytes=disk or None))
        return inv


base.register(NutanixConnector())

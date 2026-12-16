"""VMware vCenter / ESXi through the vSphere Automation REST API.

vSphere 7.0U2+ serves `/api/...`; 6.5–7.0 serve the older `/rest/...`
paths, whose bodies are wrapped in {"value": ...}. Both are tried.

The REST API lists clusters, hosts, VMs and datastores with their state,
sizing and power, but it publishes no utilisation figures (those live in
the SOAP PerformanceManager), so `cpu_pct` / `memory_pct` stay None here.
ESXi hosts that are also polled by SNMP keep their HOST-RESOURCES CPU and
memory charts as before.
"""
from __future__ import annotations

import asyncio
import base64
import json

from app.core import http_client
from app.virt import base
from app.virt.base import AuthError, ClusterInfo, ConnectorError, Endpoint, HostInfo, Inventory, VmInfo

MAX_GUEST_LOOKUPS = 200
GUEST_CONCURRENCY = 8
HOST_STATES = {"CONNECTED": "connected", "DISCONNECTED": "disconnected",
               "NOT_RESPONDING": "not_responding"}


class VmwareConnector:
    platform = "vmware"
    credential_type = "vcenter"
    default_port = 443

    async def _login(self, url, conn, secret):
        auth = base64.b64encode(f"{conn.username or ''}:{secret}".encode()).decode()
        hdr = {"Authorization": f"Basic {auth}", "Accept": "application/json"}
        for prefix, path in (("/api", "/api/session"), ("/rest", "/rest/com/vmware/cis/session")):
            status, _, body = await http_client.request("POST", url + path, headers=hdr,
                                                        body=b"", verify=conn.verify_tls)
            if status == 404:
                continue
            if status in (401, 403):
                raise AuthError("vCenter refused the user name or password")
            if status not in (200, 201):
                raise ConnectorError(f"vCenter login failed (HTTP {status})")
            token = json.loads(body or b"null")
            if isinstance(token, dict):
                token = token.get("value")
            if not token:
                raise ConnectorError("vCenter returned no session")
            return prefix, str(token)
        raise ConnectorError("This server has no vSphere REST API (/api or /rest)")

    async def _get(self, url, prefix, path, token, verify):
        full = f"{url}{prefix}{path}"
        status, _, body = await http_client.request(
            "GET", full, headers={"vmware-api-session-id": token, "Accept": "application/json"},
            verify=verify)
        if status != 200:
            raise ConnectorError(f"vCenter {path} failed (HTTP {status})")
        data = json.loads(body or b"null")
        if prefix == "/rest" and isinstance(data, dict) and "value" in data:
            data = data["value"]
        return data

    async def collect(self, conn: Endpoint, secret: str) -> Inventory:
        url = base.base_url(conn, self.default_port)
        try:
            prefix, token = await self._login(url, conn, secret)
        except (OSError, http_client.HttpError) as e:
            raise ConnectorError(f"Cannot reach vCenter: {type(e).__name__}") from None
        try:
            get = lambda p: self._get(url, prefix, p, token, conn.verify_tls)  # noqa: E731
            clusters = await get("/vcenter/cluster") or []
            hosts = await get("/vcenter/host") or []
            vms = await get("/vcenter/vm") or []
            try:
                datastores = await get("/vcenter/datastore") or []
            except ConnectorError:
                datastores = []
            # Which host sits in which cluster: one filtered list per cluster.
            host_cluster: dict[str, str] = {}
            vm_host: dict[str, str] = {}
            for c in clusters:
                cid = c.get("cluster")
                filt = "?clusters=" if prefix == "/api" else "?filter.clusters="
                for h in await get(f"/vcenter/host{filt}{cid}") or []:
                    host_cluster[h.get("host")] = cid
            hfilt = "?hosts=" if prefix == "/api" else "?filter.hosts="
            for h in hosts:
                for v in await get(f"/vcenter/vm{hfilt}{h.get('host')}") or []:
                    vm_host[v.get("vm")] = h.get("host")
            ips = await self._guest_ips(get, [v for v in vms if v.get("power_state") == "POWERED_ON"])
            inv = Inventory()
            for c in clusters:
                inv.clusters.append(ClusterInfo(
                    external_id=str(c.get("cluster")), name=c.get("name") or str(c.get("cluster")),
                    detail={k: c.get(k) for k in ("ha_enabled", "drs_enabled") if k in c}))
            for h in hosts:
                hid = str(h.get("host"))
                inv.hosts.append(HostInfo(
                    external_id=hid, name=h.get("name") or hid,
                    cluster_external_id=host_cluster.get(hid),
                    address=h.get("name") if _looks_ip(h.get("name")) else None,
                    state=HOST_STATES.get(h.get("connection_state"), (h.get("connection_state") or "").lower() or None),
                    power_state=base.power(h.get("power_state"))))
            for v in vms:
                vid = str(v.get("vm"))
                mem = v.get("memory_size_MiB")
                inv.vms.append(VmInfo(
                    external_id=vid, name=v.get("name") or vid, host_external_id=vm_host.get(vid),
                    power_state=base.power(v.get("power_state")),
                    guest_os=(ips.get(vid) or {}).get("os"),
                    ip_addresses=(ips.get(vid) or {}).get("ips") or [],
                    vcpus=base.to_int(v.get("cpu_count")),
                    memory_bytes=int(mem) * 1024 * 1024 if mem is not None else None))
            if datastores:
                ds = {"datastores": len(datastores),
                      "datastore_capacity_bytes": sum(d.get("capacity") or 0 for d in datastores),
                      "datastore_free_bytes": sum(d.get("free_space") or 0 for d in datastores)}
                # The REST list does not say which cluster mounts which
                # datastore, so the totals are the vCenter's.
                for item in inv.clusters or inv.hosts:
                    item.detail.update(ds)
            return inv
        except (OSError, http_client.HttpError, ValueError) as e:
            raise ConnectorError(f"vCenter inventory read failed: {type(e).__name__}") from None
        finally:
            path = "/api/session" if prefix == "/api" else "/rest/com/vmware/cis/session"
            try:
                await http_client.request("DELETE", url + path,
                                          headers={"vmware-api-session-id": token},
                                          verify=conn.verify_tls, timeout=10)
            except Exception:
                pass

    async def _guest_ips(self, get, vms) -> dict:
        sem = asyncio.Semaphore(GUEST_CONCURRENCY)
        out: dict = {}

        async def one(v):
            async with sem:
                try:
                    g = await get(f"/vcenter/vm/{v.get('vm')}/guest/identity")
                except Exception:
                    return
                if isinstance(g, dict):
                    out[str(v.get("vm"))] = {
                        "ips": [g["ip_address"]] if g.get("ip_address") else [],
                        "os": (g.get("full_name") or {}).get("default_message")
                        if isinstance(g.get("full_name"), dict) else g.get("name")}
        await asyncio.gather(*(one(v) for v in vms[:MAX_GUEST_LOOKUPS]))
        return out


def _looks_ip(v) -> bool:
    import ipaddress
    try:
        ipaddress.ip_address(str(v))
        return True
    except ValueError:
        return False


base.register(VmwareConnector())

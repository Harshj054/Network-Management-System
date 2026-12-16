"""Citrix Hypervisor / XenServer / XCP-ng through XAPI (XML-RPC).

One connection is one pool (cluster). Host CPU use is the mean of the
host's physical CPU utilisations; memory from host_metrics. VM figures come
from VM_metrics (vCPUs, memory) and VM_guest_metrics (addresses, OS) when
the guest tools report them. Templates, snapshots and dom0 are skipped.
"""
from __future__ import annotations

import asyncio
import ssl
import xmlrpc.client

from app.virt import base
from app.virt.base import AuthError, ClusterInfo, ConnectorError, Endpoint, HostInfo, Inventory, VmInfo

NULL = "OpaqueRef:NULL"


class _Transport(xmlrpc.client.SafeTransport):
    def __init__(self, verify: bool, timeout: float = 30):
        ctx = ssl.create_default_context()
        if not verify:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        super().__init__(context=ctx)
        self.timeout = timeout

    def make_connection(self, host):
        c = super().make_connection(host)
        c.timeout = self.timeout
        return c


class _PlainTransport(xmlrpc.client.Transport):
    def __init__(self, timeout: float = 30):
        super().__init__()
        self.timeout = timeout

    def make_connection(self, host):
        c = super().make_connection(host)
        c.timeout = self.timeout
        return c


def _value(res):
    if not isinstance(res, dict) or res.get("Status") != "Success":
        err = (res or {}).get("ErrorDescription") if isinstance(res, dict) else None
        code = err[0] if isinstance(err, list) and err else "unknown error"
        if code in ("SESSION_AUTHENTICATION_FAILED",):
            raise AuthError("XAPI refused the user name or password")
        if code == "HOST_IS_SLAVE":
            raise ConnectorError("This host is a pool member; connect to the pool master")
        raise ConnectorError(f"XAPI call failed: {code}")
    return res.get("Value")


def _collect_sync(url: str, conn: Endpoint, secret: str) -> Inventory:
    transport = _Transport(conn.verify_tls) if url.startswith("https") else _PlainTransport()
    proxy = xmlrpc.client.ServerProxy(url, transport=transport, allow_none=True)
    session = _value(proxy.session.login_with_password(conn.username or "", secret, "2.0", "netorbit"))
    try:
        def all_records(cls):
            return _value(getattr(proxy, cls).get_all_records(session)) or {}
        pools = all_records("pool")
        hosts = all_records("host")
        host_metrics = all_records("host_metrics")
        host_cpus = all_records("host_cpu")
        vms = all_records("VM")
        vm_metrics = all_records("VM_metrics")
        guest = all_records("VM_guest_metrics")
    finally:
        try:
            proxy.session.logout(session)
        except Exception:
            pass
    inv = Inventory()
    pool_id = None
    for ref, p in pools.items():
        pool_id = p.get("uuid") or ref
        name = p.get("name_label") or ""
        if not name:
            master = hosts.get(p.get("master")) or {}
            name = master.get("name_label") or "Pool"
        inv.clusters.append(ClusterInfo(external_id=pool_id, name=name))
    cpu_by_host: dict[str, list[float]] = {}
    for c in host_cpus.values():
        try:
            cpu_by_host.setdefault(c.get("host"), []).append(float(c.get("utilisation")))
        except (TypeError, ValueError):
            pass
    host_uuid = {}
    for ref, h in hosts.items():
        hid = h.get("uuid") or ref
        host_uuid[ref] = hid
        m = host_metrics.get(h.get("metrics")) or {}
        total = base.to_int(m.get("memory_total"))
        free = base.to_int(m.get("memory_free"))
        cpus = cpu_by_host.get(ref) or []
        sw = h.get("software_version") or {}
        inv.hosts.append(HostInfo(
            external_id=hid, name=h.get("name_label") or hid, cluster_external_id=pool_id,
            address=h.get("address"), state="connected" if m.get("live", True) else "disconnected",
            power_state="on" if h.get("enabled", True) else "off",
            version=" ".join(x for x in (sw.get("product_brand"), sw.get("product_version")) if x) or None,
            cpu_cores=len(cpus) or base.to_int((h.get("cpu_info") or {}).get("cpu_count")),
            cpu_mhz=float((h.get("cpu_info") or {}).get("speed") or 0) or None,
            cpu_pct=base.pct(100.0 * sum(cpus) / len(cpus)) if cpus else None,
            memory_bytes=total,
            memory_pct=base.pct(100.0 * (total - free) / total) if total and free is not None else None))
    for ref, v in vms.items():
        if v.get("is_a_template") or v.get("is_a_snapshot") or v.get("is_control_domain"):
            continue
        vm = vm_metrics.get(v.get("metrics")) or {}
        g = guest.get(v.get("guest_metrics")) or {}
        nets = g.get("networks") or {}
        ips = [ip for k, ip in sorted(nets.items()) if "/ip" in k and ip]
        os_v = g.get("os_version") or {}
        mem = base.to_int(vm.get("memory_actual")) or base.to_int(v.get("memory_static_max"))
        host_ref = v.get("resident_on")
        inv.vms.append(VmInfo(
            external_id=v.get("uuid") or ref, name=v.get("name_label") or ref,
            host_external_id=host_uuid.get(host_ref) if host_ref and host_ref != NULL else None,
            power_state=base.power(v.get("power_state")),
            guest_os=os_v.get("name") or os_v.get("distro"), ip_addresses=ips,
            vcpus=base.to_int(vm.get("VCPUs_number")) or base.to_int(v.get("VCPUs_max")),
            memory_bytes=mem))
    return inv


class XenConnector:
    platform = "xen"
    credential_type = "xapi"
    default_port = 443

    async def collect(self, conn: Endpoint, secret: str) -> Inventory:
        url = base.base_url(conn, self.default_port)
        try:
            return await asyncio.to_thread(_collect_sync, url, conn, secret)
        except ConnectorError:
            raise
        except (OSError, xmlrpc.client.Error, ValueError) as e:
            raise ConnectorError(f"Cannot read XAPI: {type(e).__name__}") from None


base.register(XenConnector())

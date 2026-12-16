"""Microsoft Hyper-V hosts and failover clusters through PowerShell Remoting.

The NMS talks to the Hyper-V hosts themselves (Windows Server 2016, 2019,
2022 and 2025), not to Hyper-V Manager, over WinRM:

* always HTTPS (default port 5986), with certificate checking unless the
  connection turns it off;
* Negotiate authentication (NTLM, or Kerberos where available); Basic and
  CredSSP are never offered, so the password is never sent in the clear or
  delegated to the host;
* optionally a JEA (Just Enough Administration) endpoint, which limits the
  account to the read-only cmdlets below (see docs/hyperv/).

Commands are a fixed list of cmdlets with constant parameters, sent as
command invocations (never script text), which is also all a JEA session in
NoLanguage mode accepts. Nothing a user typed becomes part of a command: the
only server-supplied values used as parameters are the virtual disk paths
that `Get-VMHardDiskDrive` itself returned, passed as data to `Get-VHD`.

A connection points at one host. If that host is a cluster node, the other
nodes are found with `Get-ClusterNode` and read the same way, each in its
own session; a node that is down or unreachable is listed with its state,
and its previously known VMs are kept (see `Inventory.unreachable_hosts`)
rather than the whole poll failing.
"""
from __future__ import annotations

import asyncio
import re
import socket
from datetime import timedelta

from app.virt import base
from app.virt.base import (
    AuthError, ClusterInfo, ConnectorError, Endpoint, HostInfo, Inventory, VmInfo,
)

DEFAULT_PORT = 5986
CONNECT_TIMEOUT = 10        # seconds to open the TCP/TLS connection
OPERATION_TIMEOUT = 30      # WinRM operation timeout (server side)
READ_TIMEOUT = 45           # must exceed the operation timeout
NODE_CONCURRENCY = 4
DEFAULT_ENDPOINT = "Microsoft.PowerShell"

# (key, cmdlet, constant parameters). Order matters only for readability.
HOST_COMMANDS = (
    ("os", "Get-CimInstance", {"ClassName": "Win32_OperatingSystem"}),
    ("cs", "Get-CimInstance", {"ClassName": "Win32_ComputerSystem"}),
    ("cpu", "Get-CimInstance", {"ClassName": "Win32_Processor"}),
    ("vmhost", "Get-VMHost", {}),
    ("vms", "Get-VM", {}),
    ("nics", "Get-VMNetworkAdapter", {"VMName": "*"}),
    ("disks", "Get-VMHardDiskDrive", {"VMName": "*"}),
    ("kvp", "Get-CimInstance", {"Namespace": "root/virtualization/v2",
                                "ClassName": "Msvm_KvpExchangeComponent"}),
)
CLUSTER_COMMANDS = (
    ("cluster", "Get-Cluster", {}),
    ("nodes", "Get-ClusterNode", {}),
)
REQUIRED = ("vms",)          # without Get-VM there is nothing to report

# Get-VM's State values. Saved and Paused VMs hold memory but run nothing.
STATES = {"running": "on", "off": "off", "saved": "suspended", "paused": "suspended",
          "fastsaved": "suspended"}
NODE_STATES = {"up": "connected", "down": "disconnected", "paused": "maintenance",
               "joining": "disconnected"}

_USER = re.compile(r"^(?:[^\s\\@]+\\[^\s\\@]+|[^\s\\@]+@[^\s\\@]+|[^\s\\@]+)$")
_ENDPOINT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_DURATION = re.compile(r"^-?P(?:(\d+(?:\.\d+)?)D)?(?:T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?"
                       r"(?:(\d+(?:\.\d+)?)S)?)?$")
_KVP_ITEM = re.compile(r'<PROPERTY NAME="(Name|Data)"[^>]*>\s*<VALUE>([^<]*)</VALUE>', re.I)


# ── value helpers ───────────────────────────────────────────────────────────

def plain(obj, depth: int = 0):
    """A deserialized PowerShell object as plain Python: dicts of properties,
    lists, and enums/structs as their string form."""
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    if isinstance(obj, (list, tuple)):
        return [plain(o, depth + 1) for o in obj][:512]
    if isinstance(obj, dict):
        return {str(k): plain(v, depth + 1) for k, v in obj.items()}
    props = {}
    for attr in ("adapted_properties", "extended_properties"):
        p = getattr(obj, attr, None)
        if isinstance(p, dict):
            props.update(p)
    if props and depth < 2:
        return {str(k): plain(v, depth + 1) for k, v in props.items()}
    text = getattr(obj, "to_string", None)
    if text is not None:
        return str(text)
    sets = getattr(obj, "property_sets", None)
    if sets:
        return plain(sets[0], depth + 1)
    return str(obj)


def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def duration_seconds(v) -> int | None:
    """TimeSpan as deserialized by PSRP (ISO 8601 duration text), or seconds."""
    if isinstance(v, timedelta):
        return int(v.total_seconds())
    if isinstance(v, (int, float)):
        return int(v)
    m = _DURATION.match(str(v or "").strip())
    if not m or not any(m.groups()):
        return None
    d, h, mi, s = (float(x) if x else 0.0 for x in m.groups())
    return int(d * 86400 + h * 3600 + mi * 60 + s)


def kvp_items(entry: dict) -> dict:
    """Guest intrinsic key/value items (OSName, FullyQualifiedDomainName...).
    The values are small CIM XML snippets; read with a regex so no XML
    entity is ever expanded."""
    out = {}
    for item in entry.get("GuestIntrinsicExchangeItems") or []:
        found = dict((k.lower(), v) for k, v in _KVP_ITEM.findall(str(item)))
        if found.get("name") and "data" in found:
            out[found["name"]] = found["data"][:200]
    return out


def _resolve(server: str) -> str | None:
    try:
        return socket.getaddrinfo(server, None, type=socket.SOCK_STREAM)[0][4][0]
    except (OSError, IndexError):
        return None


# ── the PowerShell session (blocking; runs in a thread) ─────────────────────

def run_host(server: str, port: int, username: str, password: str, verify: bool,
             endpoint: str | None, with_cluster: bool) -> dict:
    """Run the fixed command list on one host. Returns {key: [objects] | None}
    (None when that command failed), plus "_address" (the IP connected to).
    Raises the library's exceptions; `classify` turns them into safe ones."""
    from pypsrp.powershell import PowerShell, RunspacePool
    from pypsrp.wsman import WSMan

    commands = HOST_COMMANDS + (CLUSTER_COMMANDS if with_cluster else ())
    wsman = WSMan(server, port=port, username=username, password=password, ssl=True,
                  auth="negotiate", cert_validation=verify, encryption="auto",
                  connection_timeout=CONNECT_TIMEOUT, operation_timeout=OPERATION_TIMEOUT,
                  read_timeout=READ_TIMEOUT, reconnection_retries=0, no_proxy=True)
    out: dict = {"_address": _resolve(server)}
    with wsman, RunspacePool(wsman, configuration_name=endpoint or DEFAULT_ENDPOINT) as pool:
        def invoke(cmdlet: str, params: dict):
            ps = PowerShell(pool)
            ps.add_cmdlet(cmdlet)
            for k, v in params.items():
                ps.add_parameter(k, v)
            result = ps.invoke()
            if ps.had_errors and not result:
                return None
            return [plain(o) for o in result or []]

        for key, cmdlet, params in commands:
            out[key] = invoke(cmdlet, params)
            if key in REQUIRED and out[key] is None:
                raise ConnectorError(f"The account cannot run {cmdlet} on {server} "
                                     "(use the NMS JEA endpoint, see docs/hyperv)")
        paths = [d.get("Path") for d in out.get("disks") or [] if isinstance(d, dict) and d.get("Path")]
        out["vhds"] = invoke("Get-VHD", {"Path": paths[:256]}) if paths else []
    return out


def classify(e: Exception, server: str, port: int) -> ConnectorError:
    """A library exception as a message safe to store and show."""
    if isinstance(e, ConnectorError):
        return e
    name = type(e).__name__
    where = f"{server}:{port}"
    try:
        from pypsrp import exceptions as px
    except ImportError:              # pragma: no cover - dependency missing
        px = None
    if px is not None and isinstance(e, px.AuthenticationError):
        return AuthError("Hyper-V refused the user name or password")
    if px is not None and isinstance(e, px.WinRMTransportError):
        code = getattr(e, "code", None)
        if code == 401:
            return AuthError("Hyper-V refused the user name or password")
        if code == 403:
            return ConnectorError(f"WinRM on {where} refused the account (check the JEA role mapping)")
        return ConnectorError(f"WinRM on {where} failed (HTTP {code})")
    if px is not None and isinstance(e, px.WSManFaultError):
        reason = str(getattr(e, "reason", "") or "").lower()
        if "session configuration" in reason or "configurationname" in reason.replace(" ", ""):
            return ConnectorError(f"The JEA endpoint was not found on {where}")
        if getattr(e, "code", None) == 5 or "access is denied" in reason:
            return ConnectorError(f"Access denied on {where} (check the JEA role mapping)")
        return ConnectorError(f"WinRM on {where} returned a fault")
    if "SSLError" in name or "CertificateError" in name:
        return ConnectorError(f"The TLS certificate of {where} is not trusted "
                              "(use the host's DNS name and a trusted certificate, or turn off verification)")
    if "Timeout" in name:
        return ConnectorError(f"WinRM on {where} did not answer in time")
    if "ConnectionError" in name or isinstance(e, OSError):
        return ConnectorError(f"Cannot reach WinRM on {where}")
    return ConnectorError(f"PowerShell Remoting to {where} failed: {name}")


# ── building the inventory ──────────────────────────────────────────────────

def _first(rows) -> dict:
    return rows[0] if rows and isinstance(rows[0], dict) else {}


def host_info(name_hint: str, data: dict, cluster_id: str | None, state: str) -> HostInfo:
    os_, cs, vmh = _first(data.get("os")), _first(data.get("cs")), _first(data.get("vmhost"))
    cpus = [c for c in data.get("cpu") or [] if isinstance(c, dict)]
    name = str(cs.get("Name") or vmh.get("ComputerName") or name_hint).split(".")[0]
    total_kb, free_kb = _num(os_.get("TotalVisibleMemorySize")), _num(os_.get("FreePhysicalMemory"))
    loads = [_num(c.get("LoadPercentage")) for c in cpus if _num(c.get("LoadPercentage")) is not None]
    logical = base.to_int(vmh.get("LogicalProcessorCount")) or \
        sum(base.to_int(c.get("NumberOfLogicalProcessors")) or 0 for c in cpus) or None
    caption = str(os_.get("Caption") or "").strip()
    build = os_.get("BuildNumber")
    version = f"{caption} (build {build})" if caption and build else caption or None
    return HostInfo(
        external_id=name.lower(), name=name, cluster_external_id=cluster_id,
        address=data.get("_address"), state=state, power_state="on",
        version=version, cpu_cores=logical, cpu_mhz=_num(cpus[0].get("MaxClockSpeed")) if cpus else None,
        cpu_pct=base.pct(sum(loads) / len(loads)) if loads else None,
        memory_bytes=int(total_kb * 1024) if total_kb else (base.to_int(vmh.get("MemoryCapacity"))
                                                          or base.to_int(cs.get("TotalPhysicalMemory"))),
        memory_pct=base.pct((total_kb - free_kb) / total_kb * 100) if total_kb and free_kb is not None else None,
        detail={
            "os_version": os_.get("Version"), "physical_cores": sum(
                base.to_int(c.get("NumberOfCores")) or 0 for c in cpus) or None,
            "sockets": len(cpus) or None, "cpu_model": str(cpus[0].get("Name") or "").strip() or None if cpus else None,
            "available_memory_bytes": int(free_kb * 1024) if free_kb is not None else None,
            "domain": cs.get("Domain"), "fqdn": vmh.get("FullyQualifiedDomainName"),
        })


def vm_infos(host_id: str, data: dict) -> list[VmInfo]:
    nics, disks, vhds, kvps = {}, {}, {}, {}
    for n in data.get("nics") or []:
        if isinstance(n, dict) and n.get("VMId"):
            nics.setdefault(str(n["VMId"]).lower(), []).append(n)
    for d in data.get("disks") or []:
        if isinstance(d, dict) and d.get("VMId"):
            disks.setdefault(str(d["VMId"]).lower(), []).append(d)
    for v in data.get("vhds") or []:
        if isinstance(v, dict) and v.get("Path"):
            vhds[str(v["Path"]).lower()] = v
    for k in data.get("kvp") or []:
        if isinstance(k, dict) and k.get("SystemName"):
            kvps[str(k["SystemName"]).lower()] = kvp_items(k)

    out = []
    for vm in data.get("vms") or []:
        if not isinstance(vm, dict) or not vm.get("VMId"):
            continue
        vid = str(vm["VMId"]).lower()
        raw_state = str(vm.get("State") or "")
        power = STATES.get(raw_state.lower().replace(" ", ""), "unknown")
        running = power == "on"
        assigned = base.to_int(vm.get("MemoryAssigned")) or 0
        demand = base.to_int(vm.get("MemoryDemand")) or 0
        ips, nic_detail = [], []
        for n in nics.get(vid, []):
            addrs = n.get("IPAddresses") or []
            for a in addrs if isinstance(addrs, list) else [addrs]:
                ip = base.usable_ip(a)
                if ip and ip not in ips:
                    ips.append(ip)
            nic_detail.append({"name": n.get("Name"), "mac": n.get("MacAddress"),
                               "switch": n.get("SwitchName"), "status": n.get("Status")})
        disk_detail, disk_total = [], 0
        for d in disks.get(vid, []):
            vhd = vhds.get(str(d.get("Path") or "").lower(), {})
            size = base.to_int(vhd.get("Size"))
            disk_total += size or 0
            disk_detail.append({"path": d.get("Path"), "controller": d.get("ControllerType"),
                                "size_bytes": size, "file_size_bytes": base.to_int(vhd.get("FileSize")),
                                "vhd_type": vhd.get("VhdType")})
        guest = kvps.get(vid, {})
        dynamic = bool(vm.get("DynamicMemoryEnabled"))
        out.append(VmInfo(
            external_id=vid, name=str(vm.get("Name") or vid), host_external_id=host_id,
            power_state=power, guest_os=guest.get("OSName"), ip_addresses=ips,
            vcpus=base.to_int(vm.get("ProcessorCount")),
            memory_bytes=assigned or base.to_int(vm.get("MemoryStartup")),
            disk_bytes=disk_total or None,
            cpu_pct=base.pct(vm.get("CPUUsage")) if running else None,
            memory_pct=base.pct(demand / assigned * 100) if running and assigned and demand else None,
            detail={
                "kind": "vm", "state": raw_state or None, "status": vm.get("Status"),
                "generation": base.to_int(vm.get("Generation")), "config_version": vm.get("Version"),
                "uptime_seconds": duration_seconds(vm.get("Uptime")) if running else None,
                "clustered": bool(vm.get("IsClustered")), "replication": vm.get("ReplicationState"),
                "dynamic_memory": {
                    "enabled": dynamic, "startup_bytes": base.to_int(vm.get("MemoryStartup")),
                    "minimum_bytes": base.to_int(vm.get("MemoryMinimum")) if dynamic else None,
                    "maximum_bytes": base.to_int(vm.get("MemoryMaximum")) if dynamic else None,
                    "demand_bytes": demand or None},
                "nics": nic_detail, "disks": disk_detail,
                "guest_fqdn": guest.get("FullyQualifiedDomainName"),
                "ip_source": "integration services" if ips else "unavailable",
            }))
    return out


class HyperVConnector:
    platform = "hyperv"
    credential_type = "winrm"
    default_port = DEFAULT_PORT

    async def _read(self, server, conn: Endpoint, secret: str, with_cluster: bool) -> dict:
        port = conn.port or self.default_port
        endpoint = (conn.options or {}).get("jea_endpoint") or None
        try:
            return await asyncio.to_thread(run_host, server, port, conn.username or "", secret,
                                           conn.verify_tls, endpoint, with_cluster)
        except Exception as e:  # noqa: BLE001 - every failure becomes a safe message
            raise classify(e, server, port) from None

    async def collect(self, conn: Endpoint, secret: str) -> Inventory:
        user = (conn.username or "").strip()
        if not _USER.match(user):
            raise ConnectorError("The credential's user name must be DOMAIN\\user, user@domain or a local user")
        if not secret or any(c in secret for c in "\r\n"):
            raise ConnectorError("The credential has no usable password")
        endpoint = (conn.options or {}).get("jea_endpoint")
        if endpoint and not _ENDPOINT.match(str(endpoint)):
            raise ConnectorError("The JEA endpoint name is not valid")

        first = await self._read(conn.address, conn, secret, with_cluster=True)
        inv = Inventory()
        cluster = _first(first.get("cluster"))
        nodes = [n for n in first.get("nodes") or [] if isinstance(n, dict) and n.get("Name")]
        cluster_id = str(cluster["Name"]).lower() if cluster.get("Name") and nodes else None
        first_host = host_info(conn.address, first, cluster_id, "connected")
        inv.hosts.append(first_host)
        vms = {v.external_id: v for v in vm_infos(first_host.external_id, first)}

        if cluster_id:
            domain = str(cluster.get("Domain") or "").strip()
            node_states = {str(n["Name"]).lower(): str(n.get("State") or "") for n in nodes}
            inv.clusters.append(ClusterInfo(external_id=cluster_id, name=str(cluster["Name"]), detail={
                "domain": domain or None,
                "nodes": [{"name": str(n["Name"]), "state": str(n.get("State") or "")} for n in nodes]}))
            if first_host.external_id in node_states:
                first_host.state = NODE_STATES.get(node_states[first_host.external_id].lower(), "connected")
            others = [str(n["Name"]) for n in nodes if str(n["Name"]).lower() != first_host.external_id]
            sem = asyncio.Semaphore(NODE_CONCURRENCY)

            async def node(name: str):
                state = NODE_STATES.get(node_states[name.lower()].lower(), "disconnected")
                if state == "disconnected":
                    return name, None, "The cluster reports this node as down"
                target = f"{name}.{domain}" if domain else name
                async with sem:
                    try:
                        return name, await self._read(target, conn, secret, with_cluster=False), None
                    except ConnectorError as e:
                        return name, None, str(e)

            for name, data, error in await asyncio.gather(*(node(n) for n in others)):
                if data is None:
                    state = NODE_STATES.get(node_states[name.lower()].lower(), "disconnected")
                    inv.hosts.append(HostInfo(
                        external_id=name.lower(), name=name, cluster_external_id=cluster_id,
                        state="unreachable" if state != "disconnected" else "disconnected",
                        power_state="unknown", detail={"error": error[:300]}))
                    inv.unreachable_hosts.add(name.lower())
                    continue
                h = host_info(name, data, cluster_id,
                              NODE_STATES.get(node_states[name.lower()].lower(), "connected"))
                inv.hosts.append(h)
                for v in vm_infos(h.external_id, data):
                    # Mid live migration a VM can show on two nodes: the running copy wins.
                    seen = vms.get(v.external_id)
                    if seen is None or (seen.power_state != "on" and v.power_state == "on"):
                        vms[v.external_id] = v
        inv.vms = list(vms.values())
        return inv


base.register(HyperVConnector())

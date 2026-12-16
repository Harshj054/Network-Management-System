"""Linux KVM through libvirt's `virsh`, read-only, over SSH.

Every command runs with `virsh -r` (a read-only libvirt connection), so the
SSH account needs no rights to change anything. A connection is one host;
KVM has no cluster object here. VM CPU use needs two samples of
`cpu.time`, so the first poll after start reports none.
"""
from __future__ import annotations

import asyncio
import re
import time

from app.virt import base
from app.virt.base import AuthError, ConnectorError, Endpoint, HostInfo, Inventory, VmInfo

COMMANDS = {
    "hostname": "hostname",
    "nodeinfo": "virsh -r nodeinfo",
    "nodememstats": "virsh -r nodememstats",
    "nodecpustats": "virsh -r nodecpustats --percent",
    "version": "virsh -r version",
    "domstats": "virsh -r domstats --raw --state --cpu-total --balloon --vcpu --block",
    "domifaddr": ('for d in $(virsh -r list --name); do echo "Domain: $d"; '
                  'virsh -r domifaddr "$d" 2>/dev/null; done'),
}
STATES = {1: "on", 2: "on", 3: "suspended", 4: "off", 5: "off", 6: "off", 7: "suspended"}
SSH_TIMEOUT = 15

# (address, domain) -> (cpu.time ns, monotonic seconds)
_cpu_samples: dict[tuple[str, str], tuple[int, float]] = {}


def run_commands(host: str, port: int, user: str, password: str, commands: dict[str, str],
                 verify: bool) -> dict[str, str]:
    """Run each command over one SSH session; stdout by key. Blocking."""
    import paramiko
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.RejectPolicy() if verify else paramiko.AutoAddPolicy())
    try:
        client.connect(host, port=port, username=user, password=password, timeout=SSH_TIMEOUT,
                       banner_timeout=SSH_TIMEOUT, auth_timeout=SSH_TIMEOUT,
                       allow_agent=False, look_for_keys=False)
        out = {}
        for key, cmd in commands.items():
            _, stdout, _ = client.exec_command(cmd, timeout=SSH_TIMEOUT)
            out[key] = stdout.read(4 * 1024 * 1024).decode("utf-8", errors="replace")
        return out
    finally:
        client.close()


def _kv_colon(text: str) -> dict[str, str]:
    out = {}
    for line in (text or "").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip().lower()] = v.strip()
    return out


def _num(s) -> float | None:
    m = re.search(r"-?[\d.]+", s or "")
    return float(m.group()) if m else None


def parse_domstats(text: str) -> dict[str, dict[str, str]]:
    doms: dict[str, dict[str, str]] = {}
    cur = None
    for line in (text or "").splitlines():
        m = re.match(r"^Domain:\s*'?(.*?)'?\s*$", line.strip())
        if m:
            cur = doms.setdefault(m.group(1), {})
            continue
        if cur is not None and "=" in line:
            k, v = line.strip().split("=", 1)
            cur[k] = v
    return doms


def parse_domifaddr(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    cur = None
    for line in (text or "").splitlines():
        m = re.match(r"^Domain:\s*(.+?)\s*$", line)
        if m:
            cur = out.setdefault(m.group(1), [])
            continue
        m = re.search(r"\bipv[46]\s+([0-9a-fA-F.:]+)/\d+", line)
        if cur is not None and m and m.group(1) not in cur:
            cur.append(m.group(1))
    return out


def parse(address: str, out: dict[str, str], now: float | None = None) -> Inventory:
    now = time.monotonic() if now is None else now
    info = _kv_colon(out.get("nodeinfo"))
    mem = _kv_colon(out.get("nodememstats"))
    cpu = _kv_colon(out.get("nodecpustats"))
    total_kib = _num(mem.get("total")) or _num(info.get("memory size"))
    free_kib = _num(mem.get("free"))
    avail = sum(_num(mem.get(k)) or 0 for k in ("free", "buffers", "cached")) if free_kib is not None else None
    usage = _num(cpu.get("usage"))
    if usage is None and _num(cpu.get("idle")) is not None:
        usage = 100.0 - _num(cpu.get("idle"))
    name = (out.get("hostname") or "").strip() or address
    hv = re.search(r"Running hypervisor:\s*(.+)", out.get("version") or "")
    host = HostInfo(
        external_id=name, name=name, address=address, state="connected", power_state="on",
        version=hv.group(1).strip() if hv else None,
        cpu_cores=base.to_int(_num(info.get("cpu(s)"))),
        cpu_mhz=_num(info.get("cpu frequency")), cpu_pct=base.pct(usage),
        memory_bytes=int(total_kib * 1024) if total_kib else None,
        memory_pct=base.pct(100.0 * (total_kib - avail) / total_kib) if total_kib and avail is not None else None)
    inv = Inventory(hosts=[host])
    ips = parse_domifaddr(out.get("domifaddr"))
    for dom, st in parse_domstats(out.get("domstats")).items():
        state = STATES.get(base.to_int(st.get("state.state")) or 0, "unknown")
        vcpus = base.to_int(st.get("vcpu.current")) or base.to_int(st.get("vcpu.maximum"))
        cur_kib = base.to_int(st.get("balloon.current")) or base.to_int(st.get("balloon.maximum"))
        avail_kib, unused_kib = base.to_int(st.get("balloon.available")), base.to_int(st.get("balloon.unused"))
        disk = sum(base.to_int(v) or 0 for k, v in st.items()
                   if re.fullmatch(r"block\.\d+\.capacity", k))
        cpu_pct = None
        t = base.to_int(st.get("cpu.time"))
        key = (address, dom)
        if t is not None and state == "on":
            prev = _cpu_samples.get(key)
            if prev and now > prev[1] and t >= prev[0]:
                cpu_pct = base.pct((t - prev[0]) / ((now - prev[1]) * 1e9 * (vcpus or 1)) * 100.0)
            _cpu_samples[key] = (t, now)
        inv.vms.append(VmInfo(
            external_id=dom, name=dom, host_external_id=name, power_state=state,
            ip_addresses=ips.get(dom, []), vcpus=vcpus,
            memory_bytes=cur_kib * 1024 if cur_kib else None, disk_bytes=disk or None,
            cpu_pct=cpu_pct,
            memory_pct=base.pct(100.0 * (avail_kib - unused_kib) / avail_kib)
            if avail_kib and unused_kib is not None else None))
    return inv


class KvmConnector:
    platform = "kvm"
    credential_type = "ssh"
    default_port = 22

    async def collect(self, conn: Endpoint, secret: str) -> Inventory:
        try:
            out = await asyncio.to_thread(run_commands, conn.address, conn.port or self.default_port,
                                          conn.username or "", secret, COMMANDS, conn.verify_tls)
        except ConnectorError:
            raise
        except Exception as e:
            name = type(e).__name__
            if "Authentication" in name:
                raise AuthError("The SSH server refused the user name or password") from None
            if "SSHException" in name and "not found in known_hosts" in str(e):
                raise ConnectorError("Host key unknown: add it to known_hosts or turn off verification") from None
            raise ConnectorError(f"SSH to the KVM host failed: {name}") from None
        if not (out.get("nodeinfo") or "").strip():
            raise ConnectorError("virsh gave no node information (is libvirt installed and readable?)")
        return parse(conn.address, out)


base.register(KvmConnector())

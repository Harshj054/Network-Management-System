import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronDown, ChevronRight, Container, Monitor, Server, Boxes } from 'lucide-react'
import { StatusBadge, Tag } from '../ui'
import { PLATFORM_LABEL, POWER_TONE, gib, pct } from './virt'

function Toggle({ open, onClick }) {
  const Icon = open ? ChevronDown : ChevronRight
  return <button type="button" className="ui-icon-btn" onClick={onClick} aria-label={open ? 'Collapse' : 'Expand'}><Icon size={14} /></button>
}

function Name({ id, children }) {
  return id ? <Link to={`/inventory/${id}`} style={{ color: 'var(--accent-text)' }}>{children}</Link> : <span>{children}</span>
}

export function VmRow({ vm, depth = 0 }) {
  return (
    <div className="flex items-center gap-2 py-1 text-[13px]" style={{ paddingLeft: depth * 20 + 22 }}>
      {vm.kind === 'container'
        ? <Container size={13} aria-label="Container" />
        : <Monitor size={13} aria-label="Virtual machine" />}
      <Name id={vm.device_id}>{vm.name}</Name>
      {vm.kind && <Tag tone={vm.kind === 'container' ? 'info' : undefined}>{vm.kind === 'container' ? 'Container' : 'VM'}</Tag>}
      {vm.stale && <Tag tone="warning" title="Its host could not be read in the last poll; values are the last known">Host unreachable</Tag>}
      <StatusBadge tone={POWER_TONE[vm.power_state] || 'neutral'} label={vm.power_state || 'unknown'} size="sm" />
      <span className="ui-meta text-[12px]">
        {[vm.guest_os, vm.vcpus ? `${vm.vcpus} vCPU` : null, vm.memory_bytes ? gib(vm.memory_bytes) : null,
          (vm.ip_addresses || []).slice(0, 3).join(', ') || null,
          vm.cpu_pct !== null && vm.cpu_pct !== undefined ? `CPU ${pct(vm.cpu_pct)}` : null].filter(Boolean).join(' · ')}
      </span>
    </div>
  )
}

/* "3 VMs", or "3 VMs · 2 containers" where the platform reports containers. */
function guestCount(vms) {
  const ct = vms.filter((v) => v.kind === 'container').length
  const n = vms.length - ct
  const vmText = `${n} VM${n === 1 ? '' : 's'}`
  return ct ? `${vmText} · ${ct} container${ct === 1 ? '' : 's'}` : vmText
}

export function HostRow({ host, depth = 0, defaultOpen = false }) {
  const [open, setOpen] = useState(defaultOpen)
  const vms = host.vms || []
  return (
    <div>
      <div className="flex items-center gap-2 py-1.5 text-[13px]" style={{ paddingLeft: depth * 20 }}>
        <Toggle open={open} onClick={() => setOpen(!open)} />
        <Server size={14} aria-hidden="true" />
        <Name id={host.device_id}><span className="font-medium">{host.name}</span></Name>
        {host.state && <Tag tone={host.state === 'connected' ? undefined : 'warning'}>{host.state}</Tag>}
        <span className="ui-meta text-[12px]">
          {[host.address, host.version, host.cpu_cores ? `${host.cpu_cores} cores` : null,
            `CPU ${pct(host.cpu_pct)}`, `Mem ${pct(host.memory_pct)}`, guestCount(vms)]
            .filter(Boolean).join(' · ')}
        </span>
      </div>
      {open && vms.map((v) => <VmRow key={v.id} vm={v} depth={depth + 1} />)}
    </div>
  )
}

function ClusterRow({ cluster }) {
  const [open, setOpen] = useState(true)
  const r = cluster.rollup || {}
  return (
    <div>
      <div className="flex items-center gap-2 py-1.5 text-[13px]" style={{ paddingLeft: 20 }}>
        <Toggle open={open} onClick={() => setOpen(!open)} />
        <Boxes size={14} aria-hidden="true" />
        <span className="font-semibold">{cluster.name}</span>
        <span className="ui-meta text-[12px]">
          {[`${r.hosts ?? cluster.hosts.length} hosts${r.hosts_connected !== undefined ? ` (${r.hosts_connected} connected)` : ''}`,
            r.vms !== undefined ? `${r.vms_on}/${r.vms} VMs on` : null,
            r.cpu_cores ? `${r.cpu_cores} cores` : null, r.memory_bytes ? gib(r.memory_bytes) : null,
            r.cpu_pct_avg !== null && r.cpu_pct_avg !== undefined ? `CPU avg ${pct(r.cpu_pct_avg)} / max ${pct(r.cpu_pct_max)}` : null,
            r.memory_pct_avg !== null && r.memory_pct_avg !== undefined ? `Mem avg ${pct(r.memory_pct_avg)}` : null,
            r.vcpu_per_core ? `${r.vcpu_per_core} vCPU/core` : null,
            r.memory_overcommit ? `mem overcommit ${r.memory_overcommit}×` : null].filter(Boolean).join(' · ')}
        </span>
      </div>
      {open && cluster.hosts.map((h) => <HostRow key={h.id} host={h} depth={2} />)}
    </div>
  )
}

/** Connection → cluster → host → VM (Task 8.3). */
export default function VirtTree({ connections }) {
  return (
    <div className="space-y-3">
      {connections.map((c) => (
        <div key={c.id} className="card-glass p-3">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="font-semibold">{c.name}</span>
            <Tag tone="accent">{PLATFORM_LABEL[c.platform] || c.platform}</Tag>
            <span className="ui-meta font-mono text-[12px]">{c.address}</span>
            {c.last_ok === false && <StatusBadge status="failed" label="Last poll failed" />}
          </div>
          {c.clusters.map((k) => <ClusterRow key={k.id} cluster={k} />)}
          {c.hosts.map((h) => <HostRow key={h.id} host={h} depth={1} />)}
          {c.vms.length > 0 && (
            <div className="mt-1">
              <p className="ui-meta" style={{ paddingLeft: 20 }}>VMs with no known host</p>
              {c.vms.map((v) => <VmRow key={v.id} vm={v} depth={1} />)}
            </div>
          )}
          {!c.clusters.length && !c.hosts.length && !c.vms.length && (
            <p className="ui-meta mt-1">Nothing matches, or the connection has not been polled yet.</p>
          )}
        </div>
      ))}
    </div>
  )
}

import { Link } from 'react-router-dom'
import { Card, CardHeader, StatusBadge, Tag } from '../ui'
import { HostRow } from '../virt/VirtTree'
import { PLATFORM_LABEL, POWER_TONE, gib, pct } from '../virt/virt'

/** The device's place in a virtual estate (Task 8.3): a host's VMs, or a VM's host. */
export default function DeviceVirtual({ data }) {
  if (!data?.role) return null
  const cl = data.cluster
  return (
    <Card className="p-5">
      <CardHeader
        title={data.role === 'host' ? 'Hypervisor host' : 'Virtual machine'}
        action={<Tag tone="accent">{PLATFORM_LABEL[data.platform] || data.platform}</Tag>}
      />
      {cl && (
        <p className="ui-meta mt-2">
          Cluster <strong>{cl.name}</strong>
          {cl.rollup?.hosts !== undefined && ` · ${cl.rollup.hosts} hosts · ${cl.rollup.vms_on}/${cl.rollup.vms} VMs on`}
          {cl.rollup?.cpu_pct_avg !== null && cl.rollup?.cpu_pct_avg !== undefined && ` · CPU avg ${pct(cl.rollup.cpu_pct_avg)}`}
        </p>
      )}
      {data.role === 'host' && (
        <div className="mt-3"><HostRow host={{ ...data.host, vms: data.vms }} defaultOpen /></div>
      )}
      {data.role === 'vm' && (
        <div className="mt-3 space-y-2 text-[13px]">
          <div className="flex items-center gap-2">
            <span className="font-medium">{data.vm.name}</span>
            <StatusBadge tone={POWER_TONE[data.vm.power_state] || 'neutral'} label={data.vm.power_state || 'unknown'} />
            <span className="ui-meta">
              {[data.vm.guest_os, data.vm.vcpus && `${data.vm.vcpus} vCPU`, data.vm.memory_bytes && gib(data.vm.memory_bytes),
                data.vm.disk_bytes && `disk ${gib(data.vm.disk_bytes)}`].filter(Boolean).join(' · ')}
            </span>
          </div>
          <div>
            Runs on{' '}
            {data.host ? (data.host.device_id
              ? <Link style={{ color: 'var(--accent-text)' }} to={`/inventory/${data.host.device_id}`}>{data.host.name}</Link>
              : <strong>{data.host.name}</strong>) : <span className="ui-meta">an unknown host</span>}
            {data.host && <span className="ui-meta"> · CPU {pct(data.host.cpu_pct)} · Mem {pct(data.host.memory_pct)}</span>}
          </div>
        </div>
      )}
    </Card>
  )
}

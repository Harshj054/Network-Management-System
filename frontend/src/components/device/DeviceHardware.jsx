import { useEffect, useState } from 'react'
import { Cpu } from 'lucide-react'
import api from '../../api'
import { Card, CardHeader, Callout, EmptyState, Tag, TableSkeleton, friendlyError } from '../ui'
import { fmtRelative } from '../../utils/format'
import LifecycleBadge from '../lifecycle/LifecycleBadge'
import { fmtDay } from '../lifecycle/lifecycle'

const CLASS_LABEL = {
  chassis: 'Chassis', module: 'Module', powerSupply: 'Power supply', fan: 'Fan', stack: 'Stack',
  container: 'Slot', cpu: 'CPU', backplane: 'Backplane', other: 'Other', unknown: 'Unknown',
}

function LifeDates({ l }) {
  if (!l) return null
  return (
    <span className="ui-meta text-[12px]">
      EoS {fmtDay(l.end_of_sale)} · LDoS {fmtDay(l.last_day_of_support)}
      {l.replacement ? ` · replace with ${l.replacement}` : ''}
    </span>
  )
}

/** ENTITY-MIB physical inventory and lifecycle dates (Task 8.4). */
export default function DeviceHardware({ deviceId }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    let live = true
    api.get(`/devices/${deviceId}/hardware`)
      .then((r) => { if (live) setData(r.data) })
      .catch((err) => { if (live) setError(friendlyError(err, 'Could not load the hardware inventory')) })
    return () => { live = false }
  }, [deviceId])

  return (
    <Card className="p-5">
      <CardHeader title="Hardware and lifecycle" />
      {error && <Callout tone="danger">{error}</Callout>}
      {!data && !error && <TableSkeleton rows={4} />}
      {data && (
        <>
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2 mt-3">
            <div><span className="ui-eyebrow">Chassis serial</span><div className="font-mono">{data.serial_number || 'Not reported'}</div></div>
            <div><span className="ui-eyebrow">Model</span><div>{data.model || '—'}</div></div>
            <div>
              <span className="ui-eyebrow">Model lifecycle</span>
              <div className="flex items-center gap-2">
                <LifecycleBadge status={data.lifecycle?.status || 'unknown'} />
                <LifeDates l={data.lifecycle} />
              </div>
            </div>
            {data.modules_worst_status && (
              <div><span className="ui-eyebrow">Worst module</span><div><LifecycleBadge status={data.modules_worst_status} /></div></div>
            )}
          </div>
          {data.components.length === 0 ? (
            <EmptyState icon={Cpu} title="No physical inventory"
              description="The device has not reported an ENTITY-MIB inventory. The hardware collector reads it hourly over SNMP." />
          ) : (
            <div className="overflow-x-auto mt-4">
              <table className="ui-table w-full">
                <thead>
                  <tr><th>Class</th><th>Name</th><th>Model</th><th>Serial</th><th>HW</th><th>FW</th><th>SW</th>
                    <th>FRU</th><th>Lifecycle</th><th>Last seen</th></tr>
                </thead>
                <tbody>
                  {data.components.map((c) => (
                    <tr key={c.ent_index}>
                      <td><Tag>{CLASS_LABEL[c.class] || c.class}</Tag></td>
                      <td className="text-[12px]" title={c.description || ''}>{c.name || c.description || '—'}</td>
                      <td className="font-mono text-[12px]">{c.model || '—'}</td>
                      <td className="font-mono text-[12px]">{c.serial || '—'}</td>
                      <td className="text-[12px]">{c.hw_rev || '—'}</td>
                      <td className="text-[12px]">{c.fw_rev || '—'}</td>
                      <td className="text-[12px]">{c.sw_rev || '—'}</td>
                      <td>{c.is_fru === null || c.is_fru === undefined ? '—' : c.is_fru ? 'Yes' : 'No'}</td>
                      <td>{c.lifecycle ? (
                        <div className="flex flex-col gap-0.5"><LifecycleBadge status={c.lifecycle.status} /><LifeDates l={c.lifecycle} /></div>
                      ) : <span className="ui-meta">—</span>}</td>
                      <td className="ui-meta">{fmtRelative(c.last_seen)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </Card>
  )
}

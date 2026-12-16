import { useCallback, useEffect, useState } from 'react'
import { Activity } from 'lucide-react'
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import api from '../../api'
import { Card, CardHeader, Callout, EmptyState, SegmentedControl, StatusBadge, Tag, TableSkeleton, friendlyError } from '../ui'
import { fmtRelative } from '../../utils/format'
import { OP_LABEL, QOS_METRIC_LABEL, SERIES_COLORS, SOURCE_LABEL, fmtNum } from './qosFormat'

const WINDOWS = [
  { key: '1', label: '1h' }, { key: '6', label: '6h' }, { key: '24', label: '24h' }, { key: '168', label: '7d' },
]

function ProbeChart({ series, hours }) {
  const names = Object.keys(series || {})
  if (!names.length) return <p className="ui-meta mt-2">No samples in this window.</p>
  const rows = {}
  names.forEach((n) => (series[n] || []).forEach(([t, v]) => {
    rows[t] = rows[t] || { t }
    rows[t][n] = v
  }))
  const data = Object.values(rows).sort((a, b) => (a.t < b.t ? -1 : 1))
  const tick = (t) => {
    const d = new Date(t)
    return Number(hours) > 24 ? d.toLocaleDateString([], { day: '2-digit', month: 'short' })
      : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  }
  return (
    <div style={{ height: 200 }} className="mt-2">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 6, right: 12, left: 0, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="var(--border-subtle)" />
          <XAxis dataKey="t" tickFormatter={tick} tick={{ fontSize: 11 }} minTickGap={30} />
          <YAxis tick={{ fontSize: 11 }} width={44} />
          <Tooltip labelFormatter={(t) => new Date(t).toLocaleString()} />
          <Legend wrapperStyle={{ fontSize: 11 }} />
          {names.map((n, i) => (
            <Line key={n} type="monotone" dataKey={n} name={QOS_METRIC_LABEL[n] || n}
              stroke={SERIES_COLORS[i % SERIES_COLORS.length]} dot={false} strokeWidth={1.6} connectNulls />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}

/** WAN QoS probes on this device and towards it (Task 8.1). */
export default function DeviceWanQos({ deviceId }) {
  const [hours, setHours] = useState('24')
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [open, setOpen] = useState(null)

  const load = useCallback(async () => {
    try {
      const res = await api.get(`/devices/${deviceId}/wan-qos`, { params: { hours } })
      setData(res.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Could not load WAN QoS probes'))
    }
  }, [deviceId, hours])

  // load sets state only after awaiting the request.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const probes = data?.probes || []
  return (
    <Card className="p-5">
      <CardHeader
        title="WAN QoS probes"
        action={<SegmentedControl items={WINDOWS} value={hours} onChange={setHours} ariaLabel="Window" />}
      />
      {error && <Callout tone="danger">{error}</Callout>}
      {!data && !error && <TableSkeleton rows={4} />}
      {data && probes.length === 0 && (
        <EmptyState
          icon={Activity}
          title="No probes yet"
          description="IP SLA (Cisco), RPM (Juniper) and NQA (Huawei) operations configured on the device are read by the WAN QoS collector, and the NMS runs its own ICMP probe towards every device. Results appear after the first collection."
        />
      )}
      {probes.length > 0 && (
        <div className="overflow-x-auto mt-3">
          <table className="ui-table w-full">
            <thead>
              <tr><th>Source</th><th>Probe</th><th>Type</th><th>Target</th><th>State</th>
                <th className="text-right">RTT</th><th className="text-right">Jitter</th>
                <th className="text-right">Loss</th><th className="text-right">Latency</th>
                <th className="text-right">Response</th><th>Last seen</th></tr>
            </thead>
            <tbody>
              {probes.map((p) => {
                const v = p.values || {}
                const key = `${p.source}:${p.key}`
                return [
                  <tr key={key} onClick={() => setOpen(open === key ? null : key)} style={{ cursor: 'pointer' }}>
                    <td><Tag>{SOURCE_LABEL[p.source] || p.source}</Tag></td>
                    <td className="font-mono text-[12px]">{p.name || p.key}</td>
                    <td>{OP_LABEL[p.op_type] || p.op_type}</td>
                    <td className="font-mono text-[12px]">{p.target || '—'}</td>
                    <td>{p.ok === null || p.ok === undefined ? <StatusBadge status="unknown" />
                      : <StatusBadge status={p.ok ? 'ok' : 'failed'} />}</td>
                    <td className="text-right ui-num">{fmtNum(v.rtt_ms, 'ms')}</td>
                    <td className="text-right ui-num">{fmtNum(v.jitter_ms, 'ms')}</td>
                    <td className="text-right ui-num">{fmtNum(v.loss_pct, '%')}</td>
                    <td className="text-right ui-num">{fmtNum(v.latency_ms, 'ms')}</td>
                    <td className="text-right ui-num">{fmtNum(v.response_ms, 'ms')}</td>
                    <td className="ui-meta">{fmtRelative(p.last_seen)}</td>
                  </tr>,
                  open === key && (
                    <tr key={`${key}-chart`}><td colSpan={11}><ProbeChart series={p.series} hours={hours} /></td></tr>
                  ),
                ]
              })}
            </tbody>
          </table>
          <p className="ui-meta mt-2">Select a probe to chart it.</p>
        </div>
      )}
    </Card>
  )
}

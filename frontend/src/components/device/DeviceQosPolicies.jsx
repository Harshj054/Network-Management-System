import { useCallback, useEffect, useState } from 'react'
import { Layers } from 'lucide-react'
import { CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import api from '../../api'
import { Card, CardHeader, Callout, EmptyState, Tag, TableSkeleton, friendlyError } from '../ui'
import { fmtRelative } from '../../utils/format'
import { SERIES_COLORS, fmtBps, fmtNum } from './qosFormat'

const TYPE_LABEL = {
  policymap: 'Policy', classmap: 'Class', match: 'Match', queueing: 'Queueing', red: 'WRED',
  shaping: 'Shaping', police: 'Police', set: 'Set', compression: 'Compression', account: 'Account',
}
const CHART_METRICS = ['cbqos_pre_bps', 'cbqos_post_bps', 'cbqos_drop_bps']

function ClassChart({ deviceId, node }) {
  const [data, setData] = useState(null)
  useEffect(() => {
    let live = true
    api.get(`/devices/${deviceId}/qos-policies/series`, {
      params: { path: node.detail.path, interface: node.interface || String(node.if_index || ''), direction: node.direction || '', hours: 6 },
    }).then((r) => {
      if (!live) return
      const rows = {}
      CHART_METRICS.forEach((m) => (r.data.series[m] || []).forEach(([t, v]) => {
        rows[t] = rows[t] || { t }
        rows[t][m] = v
      }))
      setData(Object.values(rows).sort((a, b) => (a.t < b.t ? -1 : 1)))
    }).catch(() => live && setData([]))
    return () => { live = false }
  }, [deviceId, node])
  if (!data) return <p className="ui-meta">Loading…</p>
  if (!data.length) return <p className="ui-meta">No samples in the last 6 hours.</p>
  return (
    <div style={{ height: 190 }}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 6, right: 12, left: 0, bottom: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke="var(--border-subtle)" />
          <XAxis dataKey="t" tickFormatter={(t) => new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} tick={{ fontSize: 11 }} />
          <YAxis tickFormatter={fmtBps} tick={{ fontSize: 11 }} width={64} />
          <Tooltip labelFormatter={(t) => new Date(t).toLocaleString()} formatter={(v) => fmtBps(v)} />
          <Legend wrapperStyle={{ fontSize: 11 }} />
          {CHART_METRICS.map((m, i) => (
            <Line key={m} dataKey={m} name={{ cbqos_pre_bps: 'Pre-policy', cbqos_post_bps: 'Post-policy', cbqos_drop_bps: 'Dropped' }[m]}
              stroke={SERIES_COLORS[i]} dot={false} strokeWidth={1.6} connectNulls />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}

function statsText(s) {
  const bits = []
  if (s.cbqos_pre_bps !== undefined) bits.push(`pre ${fmtBps(s.cbqos_pre_bps)}`)
  if (s.cbqos_post_bps !== undefined) bits.push(`post ${fmtBps(s.cbqos_post_bps)}`)
  if (s.cbqos_drop_bps !== undefined) bits.push(`drop ${fmtBps(s.cbqos_drop_bps)}`)
  if (s.cbqos_drop_pct !== undefined) bits.push(`drop ${fmtNum(s.cbqos_drop_pct, '%', 2)}`)
  if (s.cbqos_util_pct !== undefined) bits.push(`util ${fmtNum(s.cbqos_util_pct, '%')}`)
  if (s.cbqos_drop_pkts !== undefined) bits.push(`${Math.round(s.cbqos_drop_pkts)} pkts dropped`)
  return bits.join(' · ')
}

function actionText(n) {
  const d = n.detail || {}
  if (n.type === 'queueing' && d.bandwidth !== undefined) {
    return `bandwidth ${d.bandwidth} ${d.bandwidth_units === 'kbps' ? 'kbps' : `(${String(d.bandwidth_units).replace('_', ' ')})`}`
  }
  if (n.type === 'classmap' && d.match) return d.match
  return ''
}

function Node({ node, depth, deviceId, selected, onSelect }) {
  const isClass = node.type === 'classmap'
  const key = `${node.policy_index}.${node.object_index}`
  const nested = node.type === 'policymap' && depth > 0
  return (
    <>
      <div
        className="flex items-start gap-2 py-1.5"
        style={{ paddingLeft: depth * 18, cursor: isClass ? 'pointer' : 'default',
                 borderTop: '1px solid var(--border-subtle)' }}
        onClick={isClass ? () => onSelect(selected === key ? null : key) : undefined}
      >
        <Tag tone={node.type === 'policymap' ? 'accent' : isClass ? 'success' : 'neutral'}>
          {TYPE_LABEL[node.type] || node.type}{nested ? ' (child)' : ''}
        </Tag>
        <span className="font-medium text-[13px]">{node.name || '—'}</span>
        <span className="ui-meta text-[12px]">{actionText(node)}</span>
        {isClass && Object.keys(node.stats || {}).length > 0 && (
          <span className="ui-meta text-[12px] ml-auto ui-num">{statsText(node.stats)}</span>
        )}
      </div>
      {isClass && selected === key && (
        <div style={{ paddingLeft: depth * 18 + 8 }} className="pb-2">
          {(node.stats?.cbqos_queue_depth !== undefined || node.stats?.cbqos_queue_drops !== undefined) && (
            <p className="ui-meta">Queue depth {fmtNum(node.stats.cbqos_queue_depth, '', 0)} · queue drops {fmtNum(node.stats.cbqos_queue_drops, '', 0)}</p>
          )}
          <ClassChart deviceId={deviceId} node={node} />
        </div>
      )}
      {(node.children || []).map((c) => (
        <Node key={`${c.policy_index}.${c.object_index}`} node={c} depth={depth + 1}
          deviceId={deviceId} selected={selected} onSelect={onSelect} />
      ))}
    </>
  )
}

/** Class-based QoS policies, including nested child policies (Task 8.2). */
export default function DeviceQosPolicies({ deviceId }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [selected, setSelected] = useState(null)

  const load = useCallback(async () => {
    try {
      const res = await api.get(`/devices/${deviceId}/qos-policies`)
      setData(res.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Could not load QoS policies'))
    }
  }, [deviceId])
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  return (
    <Card className="p-5">
      <CardHeader
        title="QoS policies"
        action={data?.tree_updated_at && <span className="ui-meta">Structure read {fmtRelative(data.tree_updated_at)}</span>}
      />
      {error && <Callout tone="danger">{error}</Callout>}
      {!data && !error && <TableSkeleton rows={4} />}
      {data && data.policies.length === 0 && (
        <EmptyState
          icon={Layers}
          title="No class-based QoS policies"
          description="This tab reads CISCO-CLASS-BASED-QOS-MIB, so it only fills for Cisco devices with service policies attached to interfaces. Other vendors are not covered yet."
        />
      )}
      {data && data.policies.length > 0 && (
        <div className="mt-3 space-y-4">
          <p className="ui-meta">{data.classes} classes{data.nested ? ' · includes nested (hierarchical) policies' : ''}. Select a class to chart it.</p>
          {data.policies.map((p) => (
            <div key={`${p.policy_index}.${p.object_index}`}>
              <div className="flex items-center gap-2 mb-1">
                <span className="font-mono text-[13px] font-semibold">{p.interface || `ifIndex ${p.if_index}`}</span>
                <Tag>{p.direction || '—'}</Tag>
              </div>
              <Node node={p} depth={0} deviceId={deviceId} selected={selected} onSelect={setSelected} />
            </div>
          ))}
        </div>
      )}
    </Card>
  )
}

import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer,
} from 'recharts'
import { Activity, ArrowDown, ArrowUp, Download } from 'lucide-react'
import api from '../../api'
import {
  Button, Card, CardHeader, EmptyState, ErrorState, SegmentedControl, SelectField,
  TableSkeleton, TextField, friendlyError,
} from '../ui'
import { fmtBits } from '../../utils/format'
import { PRESET_RANGES, TIER_LABEL, fmtBucket, fmtTick } from '../../utils/timeRange'

/* Traffic per interface, device, group, branch or location (RFP #17).
 *
 * A row's figures come from the per-bucket sum of its interfaces' average
 * rates; min and max are taken over those sums, so "max" is the busiest
 * moment the whole group actually had, not the sum of every port's own
 * peak. Loopback, virtual and bundle interfaces are left out by the server
 * so a packet is not counted twice.
 */

const RX = 'var(--series-rx)'
const TX = 'var(--series-tx)'

const GROUP_BY = [
  { key: 'group', label: 'Group' },
  { key: 'branch', label: 'Branch' },
  { key: 'location', label: 'Location' },
  { key: 'device', label: 'Device' },
  { key: 'interface', label: 'Interface' },
]

function axisTick(v) {
  if (v >= 1e9) return `${(v / 1e9).toFixed(1)}G`
  if (v >= 1e6) return `${Math.round(v / 1e6)}M`
  if (v >= 1e3) return `${Math.round(v / 1e3)}k`
  return String(v)
}

function csvCell(v) {
  const s = v == null ? '' : String(v)
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

function downloadCsv(rows, groupBy, range) {
  const head = ['Name', ...(groupBy === 'interface' ? ['Device'] : ['Devices']),
    'In avg (bit/s)', 'In min', 'In max', 'In p95', 'Out avg (bit/s)', 'Out min', 'Out max', 'Out p95']
  const lines = [head.map(csvCell).join(',')]
  for (const r of rows) {
    lines.push([
      r.label, groupBy === 'interface' ? r.device : r.devices,
      r.in_avg, r.in_min, r.in_max, r.in_p95, r.out_avg, r.out_min, r.out_max, r.out_p95,
    ].map((v) => csvCell(typeof v === 'number' ? Math.round(v) : v)).join(','))
  }
  const blob = new Blob([lines.join('\n')], { type: 'text/csv' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `traffic-by-${groupBy}-${range}.csv`
  a.click()
  URL.revokeObjectURL(url)
}

function ScopeChart({ scope, label, rangeKey, interfaces, onClose }) {
  const [state, setState] = useState({ key: null, data: null, error: null })
  const key = `${scope}|${rangeKey}|${interfaces}`
  useEffect(() => {
    let cancelled = false
    api.get('/metrics/aggregate/series', {
      params: { scope, preset: rangeKey, ...(interfaces ? { interfaces } : {}) },
    })
      .then((r) => { if (!cancelled) setState({ key, data: r.data, error: null }) })
      .catch((e) => { if (!cancelled) setState({ key, data: null, error: friendlyError(e, 'Could not load the chart.') }) })
    return () => { cancelled = true }
  }, [scope, rangeKey, interfaces, key])

  const data = state.key === key ? state.data : null
  const points = useMemo(() => (data?.points || []).map((p) => ({
    ...p, time: fmtTick(p.t, rangeKey),
  })), [data, rangeKey])

  return (
    <Card className="p-5">
      <CardHeader
        title={`Traffic · ${label}`}
        action={<Button size="sm" variant="ghost" onClick={onClose}>Close</Button>}
      />
      {state.error ? <ErrorState description={state.error} /> : !data ? (
        <div className="mt-3"><TableSkeleton rows={4} columns={3} /></div>
      ) : points.length === 0 ? (
        <EmptyState icon={Activity} title="No traffic recorded" className="!py-8"
                    description="None of these devices reported interface counters in this range." />
      ) : (
        <>
          <p className="ui-meta mt-1 mb-2">
            {data.devices_with_data} of {data.devices} device{data.devices === 1 ? '' : 's'} reporting ·
            {' '}{TIER_LABEL[data.tier]} buckets · avg in {fmtBits(data.summary.in_avg)},
            {' '}max in {fmtBits(data.summary.in_max)} · avg out {fmtBits(data.summary.out_avg)},
            {' '}max out {fmtBits(data.summary.out_max)}
          </p>
          <ResponsiveContainer width="100%" height={240}>
            <AreaChart data={points} margin={{ top: 4, right: 8, left: -6, bottom: 0 }}>
              <CartesianGrid stroke="var(--chart-grid)" vertical={false} />
              <XAxis dataKey="time" tickLine={false} axisLine={false} minTickGap={28}
                     tick={{ fontSize: 10, fill: 'var(--text-muted)' }} />
              <YAxis tickLine={false} axisLine={false} width={44} tickFormatter={axisTick}
                     tick={{ fontSize: 10, fill: 'var(--text-muted)' }} />
              <Tooltip
                cursor={{ stroke: 'var(--border)' }}
                content={({ active, payload }) => (active && payload?.length ? (
                  <div className="rounded-lg p-2.5 text-[11.5px]"
                       style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', boxShadow: 'var(--elev-2)' }}>
                    <p className="ui-eyebrow mb-1">{fmtBucket(payload[0].payload.t, data.tier)}</p>
                    <p className="m-0"><ArrowDown size={11} aria-hidden="true" /> In <strong className="ui-num">{fmtBits(payload[0].payload.in_bps)}</strong></p>
                    <p className="m-0"><ArrowUp size={11} aria-hidden="true" /> Out <strong className="ui-num">{fmtBits(payload[0].payload.out_bps)}</strong></p>
                  </div>
                ) : null)}
              />
              <Area type="monotone" dataKey="in_bps" name="Inbound" stroke={RX} strokeWidth={2} fill={RX} fillOpacity={0.08} />
              <Area type="monotone" dataKey="out_bps" name="Outbound" stroke={TX} strokeWidth={2} fill={TX} fillOpacity={0.08} />
            </AreaChart>
          </ResponsiveContainer>
        </>
      )}
    </Card>
  )
}

/**
 * The traffic table and chart. With `group` set it is that group's tab:
 * grouping is limited to its branches, devices and interfaces.
 */
export default function TrafficView({ group = null }) {
  const navigate = useNavigate()
  const choices = group ? GROUP_BY.filter((g) => ['branch', 'device', 'interface'].includes(g.key)) : GROUP_BY
  const [groupBy, setGroupBy] = useState(group ? (group.branches?.length ? 'branch' : 'device') : 'device')
  const [rangeKey, setRangeKey] = useState('week')
  const [filterText, setFilterText] = useState('')
  const [interfaces, setInterfaces] = useState('')
  const [groups, setGroups] = useState([])
  const [pickedGroup, setPickedGroup] = useState('')
  const [chart, setChart] = useState(null)
  const [result, setResult] = useState({ key: null, data: null, error: null })

  const groupId = group ? group.id : (pickedGroup ? Number(pickedGroup) : null)
  const needsGroup = groupBy === 'branch' && !groupId

  useEffect(() => {
    if (group) return
    api.get('/subnet-groups').then((r) => setGroups(r.data || [])).catch(() => setGroups([]))
  }, [group])

  const reqKey = `${groupBy}|${rangeKey}|${groupId}|${interfaces}`
  useEffect(() => {
    if (needsGroup) return undefined
    let cancelled = false
    api.get('/metrics/aggregate', {
      params: {
        group_by: groupBy, preset: rangeKey, top: 500,
        ...(groupId ? { group_id: groupId } : {}),
        ...(interfaces ? { interfaces } : {}),
      },
    })
      .then((r) => { if (!cancelled) setResult({ key: reqKey, data: r.data, error: null }) })
      .catch((e) => { if (!cancelled) setResult({ key: reqKey, data: null, error: friendlyError(e, 'Traffic could not be loaded.') }) })
    return () => { cancelled = true }
  }, [groupBy, rangeKey, groupId, interfaces, needsGroup, reqKey])

  const loading = !needsGroup && result.key !== reqKey
  const rows = result.key === reqKey ? (result.data?.rows || []) : []
  const rangeLabel = PRESET_RANGES.find((r) => r.key === rangeKey)?.label

  const openRow = (r) => {
    if (groupBy === 'interface') {
      navigate(`/inventory/${r.device_id}`)
      return
    }
    setChart({ scope: r.key, label: r.label })
  }

  return (
    <div className="space-y-4">
      <Card className="p-4">
        <div className="flex flex-wrap items-end gap-3">
          <div>
            <p className="ui-label">Group by</p>
            <SegmentedControl ariaLabel="Group traffic by" value={groupBy}
                              onChange={(v) => { setGroupBy(v); setChart(null) }}
                              items={choices.map((c) => ({ key: c.key, label: c.label }))} />
          </div>
          <div>
            <p className="ui-label">Range</p>
            <SegmentedControl ariaLabel="Time range" value={rangeKey} onChange={setRangeKey}
                              items={PRESET_RANGES.map((r) => ({ key: r.key, label: r.label }))} />
          </div>
          {!group && (groupBy === 'branch' || groupBy === 'device' || groupBy === 'interface') && (
            <div className="min-w-[200px]">
              <SelectField label={groupBy === 'branch' ? 'Group' : 'Only group'} value={pickedGroup}
                           onChange={(e) => setPickedGroup(e.target.value)}>
                <option value="">{groupBy === 'branch' ? 'Choose a group…' : 'All devices'}</option>
                {groups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
              </SelectField>
            </div>
          )}
          <form className="flex items-end gap-2" onSubmit={(e) => { e.preventDefault(); setInterfaces(filterText.trim()) }}>
            <TextField label="Interfaces" placeholder="All physical, e.g. Gi*,Te*" value={filterText}
                       onChange={(e) => setFilterText(e.target.value)} maxLength={200} />
            <Button size="sm" type="submit">Apply</Button>
          </form>
          <div className="ml-auto">
            <Button size="sm" icon={Download} disabled={!rows.length}
                    onClick={() => downloadCsv(rows, groupBy, rangeKey)}>
              Export CSV
            </Button>
          </div>
        </div>
        <p className="ui-meta mt-2 mb-0">
          Rolling {rangeLabel?.toLowerCase()} ending now, IST. Loopback, virtual, tunnel and bundle
          interfaces are left out so traffic is not counted twice. Figures are SNMP interface counters.
        </p>
      </Card>

      {chart && (
        <ScopeChart scope={chart.scope} label={chart.label} rangeKey={rangeKey}
                    interfaces={interfaces} onClose={() => setChart(null)} />
      )}

      <Card className="p-0">
        {needsGroup ? (
          <EmptyState icon={Activity} title="Choose a group" description="Branches belong to a group; pick one to compare its branches." />
        ) : result.error && result.key === reqKey ? (
          <ErrorState description={result.error} />
        ) : loading ? (
          <div className="p-4"><TableSkeleton rows={6} columns={6} /></div>
        ) : rows.length === 0 && groupBy === 'group' ? (
          <EmptyState icon={Activity} title="No groups yet"
                      description="Create subnet groups to compare their traffic, or view traffic by device, interface or location." />
        ) : rows.length === 0 ? (
          <EmptyState icon={Activity} title="No traffic in this range"
                      description="Traffic appears once devices with interface counters have been polled and summarised." />
        ) : (
          <div className="overflow-x-auto">
            <table className="ui-table w-full">
              <thead>
                <tr>
                  <th scope="col">{choices.find((c) => c.key === groupBy)?.label || 'Name'}</th>
                  <th scope="col">{groupBy === 'interface' ? 'Device' : 'Devices'}</th>
                  <th className="num" scope="col">In avg</th>
                  <th className="num" scope="col">In min</th>
                  <th className="num" scope="col">In max</th>
                  <th className="num" scope="col">In p95</th>
                  <th className="num" scope="col">Out avg</th>
                  <th className="num" scope="col">Out min</th>
                  <th className="num" scope="col">Out max</th>
                  <th className="num" scope="col">Out p95</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.key} onClick={() => openRow(r)} style={{ cursor: 'pointer' }}
                      className={chart?.scope === r.key ? 'is-active' : undefined}>
                    <td className={groupBy === 'interface' ? 'ui-cell-mono' : 'ui-cell-primary'}>{r.label}</td>
                    <td className="ui-num">
                      {groupBy === 'interface' ? r.device
                        : r.devices_with_data != null && r.devices_with_data !== r.devices
                          ? `${r.devices_with_data} / ${r.devices}` : r.devices}
                    </td>
                    {['in_avg', 'in_min', 'in_max', 'in_p95', 'out_avg', 'out_min', 'out_max', 'out_p95'].map((k) => (
                      <td key={k} className="num ui-num">{r[k] == null ? '—' : fmtBits(r[k])}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {rows.length > 0 && result.data && (
          <p className="ui-meta px-4 py-2 m-0">
            {result.data.total} row{result.data.total === 1 ? '' : 's'} · {TIER_LABEL[result.data.tier]} buckets ·
            {' '}{groupBy === 'interface' ? 'click a row to open the device' : 'click a row for its chart'}
          </p>
        )}
      </Card>
    </div>
  )
}

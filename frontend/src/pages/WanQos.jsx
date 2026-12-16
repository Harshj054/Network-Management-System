import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Activity, AlertTriangle, RefreshCw, Waypoints } from 'lucide-react'
import api from '../api'
import {
  Button, Card, CardHeader, Callout, EmptyState, MetricCard, PageHeader, SearchInput, SelectField,
  StatusBadge, Tag, TableSkeleton, Checkbox, friendlyError,
} from '../components/ui'
import { fmtRelative } from '../utils/format'
import { OP_LABEL, SOURCE_LABEL, fmtNum } from '../components/device/qosFormat'

function ProbeTable({ rows, empty }) {
  if (!rows.length) return <p className="ui-meta mt-2">{empty}</p>
  return (
    <div className="overflow-x-auto mt-2">
      <table className="ui-table w-full">
        <thead>
          <tr><th>Device</th><th>Source</th><th>Probe</th><th>Type</th><th>Target</th><th>State</th>
            <th className="text-right">RTT</th><th className="text-right">Jitter</th><th className="text-right">Loss</th>
            <th className="text-right">Response</th><th>Last seen</th></tr>
        </thead>
        <tbody>
          {rows.map((p) => {
            const v = p.values || {}
            return (
              <tr key={p.id}>
                <td><Link to={`/inventory/${p.device_id}?tab=wanqos`} style={{ color: 'var(--accent-text)' }}>{p.device}</Link>
                  <div className="ui-meta font-mono text-[11px]">{p.ip_address}</div></td>
                <td><Tag>{SOURCE_LABEL[p.source] || p.source}</Tag></td>
                <td className="font-mono text-[12px]">{p.name || p.key}</td>
                <td>{OP_LABEL[p.op_type] || p.op_type}</td>
                <td className="font-mono text-[12px]">{p.target || '—'}</td>
                <td>{p.ok === null || p.ok === undefined ? <StatusBadge status="unknown" /> : <StatusBadge status={p.ok ? 'ok' : 'failed'} />}</td>
                <td className="text-right ui-num">{fmtNum(v.rtt_ms, 'ms')}</td>
                <td className="text-right ui-num">{fmtNum(v.jitter_ms, 'ms')}</td>
                <td className="text-right ui-num">{fmtNum(v.loss_pct, '%')}</td>
                <td className="text-right ui-num">{fmtNum(v.response_ms, 'ms')}</td>
                <td className="ui-meta">{fmtRelative(p.last_seen)}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

/** Estate-wide WAN QoS probes (Task 8.1). */
export default function WanQos() {
  const [source, setSource] = useState('')
  const [opType, setOpType] = useState('')
  const [includeNms, setIncludeNms] = useState(true)
  const [q, setQ] = useState('')
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const res = await api.get('/wan-qos/summary', {
        params: { source: source || undefined, op_type: opType || undefined, include_nms: includeNms },
      })
      setData(res.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Could not load the WAN QoS summary'))
    } finally {
      setLoading(false)
    }
  }, [source, opType, includeNms])
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const probes = useMemo(() => {
    const needle = q.trim().toLowerCase()
    return (data?.probes || []).filter((p) => !needle || [p.device, p.ip_address, p.name, p.key, p.target]
      .some((x) => (x || '').toLowerCase().includes(needle)))
  }, [data, q])
  const bySource = data?.by_source || {}

  return (
    <div className="space-y-4">
      <PageHeader
        title="WAN QoS"
        subtitle="Round-trip time, jitter, loss and response time from IP SLA, RPM and NQA probes on the devices, and the NMS's own ICMP probe."
        actions={<Button icon={RefreshCw} loading={loading} onClick={load}>Refresh</Button>}
      />
      {error && <Callout tone="danger">{error}</Callout>}
      <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))' }}>
        <MetricCard label="Probes" value={data?.probes?.length ?? '—'} icon={Waypoints} />
        <MetricCard label="Failing" value={data?.failing?.length ?? '—'} icon={AlertTriangle}
          valueColor={data?.failing?.length ? 'var(--danger)' : undefined} />
        {Object.entries(bySource).map(([s, c]) => (
          <MetricCard key={s} label={SOURCE_LABEL[s] || s} value={c.probes} sub={`${c.failing} failing`} icon={Activity} />
        ))}
      </div>
      <Card className="p-4">
        <div className="flex flex-wrap items-end gap-3">
          <SelectField label="Source" value={source} onChange={(e) => setSource(e.target.value)}>
            <option value="">All sources</option>
            {Object.entries(SOURCE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </SelectField>
          <SelectField label="Operation" value={opType} onChange={(e) => setOpType(e.target.value)}>
            <option value="">All operations</option>
            {Object.entries(OP_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </SelectField>
          <Checkbox label="Include NMS ICMP probes" checked={includeNms} onChange={(e) => setIncludeNms(e.target.checked)} />
          <div className="ml-auto" style={{ minWidth: 240 }}>
            <SearchInput value={q} onChange={setQ} placeholder="Device, probe or target" />
          </div>
        </div>
      </Card>
      {!data && !error && <TableSkeleton rows={6} />}
      {data && (
        <>
          {data.failing.length > 0 && (
            <Card className="p-5">
              <CardHeader title="Failing probes" />
              <ProbeTable rows={data.failing} empty="" />
            </Card>
          )}
          <div className="grid gap-4" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(420px, 1fr))' }}>
            {[['loss_pct', 'Highest loss'], ['jitter_ms', 'Highest jitter'], ['rtt_ms', 'Highest RTT'], ['response_ms', 'Slowest response']]
              .map(([k, title]) => (
                <Card key={k} className="p-5">
                  <CardHeader title={title} />
                  <ProbeTable rows={(data.worst[k] || []).slice(0, 5)} empty="No probe reports this." />
                </Card>
              ))}
          </div>
          <Card className="p-5">
            <CardHeader title={`All probes (${probes.length})`} />
            {probes.length === 0
              ? <EmptyState icon={Waypoints} title="No probes" description="Nothing matches. Probes appear once the WAN QoS collector has run on devices." />
              : <ProbeTable rows={probes} empty="" />}
          </Card>
        </>
      )}
    </div>
  )
}

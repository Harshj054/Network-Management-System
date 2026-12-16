import { useCallback, useEffect, useState } from 'react'
import { Pencil, Plus, Target, Trash2 } from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import {
  ActionMenu, Button, ConfirmDialog, EmptyState, ErrorState, MetricCard, Modal, PageHeader,
  SelectField, TableContainer, TableSkeleton, TextField, friendlyError, useToast,
} from '../components/ui'
import { ZoneBadge } from '../components/dashboards/WidgetView'
import { AGGREGATIONS, METRICS, fmtValue } from '../components/dashboards/constants'

const SOURCES = [
  { value: 'metric', label: 'Metric' },
  { value: 'availability', label: 'Availability (%)' },
  { value: 'alarms', label: 'Alarm count' },
  { value: 'devices', label: 'Device status (live)' },
]
const PERIODS = ['day', 'week', 'month', 'quarter', 'year']
const SCOPE_KEYS = [
  { key: 'group_id', label: 'Device group ID', num: true },
  { key: 'site_id', label: 'Site ID', num: true },
  { key: 'location', label: 'Location' },
  { key: 'device_type', label: 'Device type' },
  { key: 'vendor', label: 'Vendor' },
  { key: 'device_ids', label: 'Device IDs (comma-separated)' },
]
const detail = (e) => {
  const d = e?.response?.data?.detail
  return Array.isArray(d) ? d.map((x) => x.msg?.replace(/^Value error, /, '')).join('; ') : d || friendlyError(e)
}
const fmtDate = (s) => (s ? new Date(s).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }) : '')

function orderOk(direction, t, a, r) {
  if ([t, a, r].some((v) => v === '' || v == null || Number.isNaN(Number(v)))) return true
  return direction === 'higher' ? Number(t) >= Number(a) && Number(a) >= Number(r)
    : Number(t) <= Number(a) && Number(a) <= Number(r)
}

function KpiForm({ initial, onClose, onSaved }) {
  const toast = useToast()
  const [f, setF] = useState(() => ({
    name: '', description: '', source: 'availability', metric_name: 'cpu_utilization', aggregation: 'avg',
    period: 'month', direction: 'higher', unit: '%', target: 99.9, amber: 99.5, red: 99,
    ...(initial || {}),
    scope: { ...(initial?.scope || {}) },
    targets: (initial?.targets || []).map((t) => ({ ...t, end: t.end || '' })),
  }))
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }))
  const setScope = (k, v) => setF((p) => ({ ...p, scope: { ...p.scope, [k]: v } }))
  const setT = (i, k, v) => setF((p) => ({ ...p, targets: p.targets.map((t, j) => (j === i ? { ...t, [k]: v } : t)) }))

  const submit = async () => {
    setBusy(true)
    try {
      const scope = {}
      for (const s of SCOPE_KEYS) {
        const v = f.scope[s.key]
        if (v === '' || v == null) continue
        if (s.key === 'device_ids') scope[s.key] = (Array.isArray(v) ? v : String(v).split(',')).map(Number).filter(Boolean)
        else scope[s.key] = s.num ? Number(v) : v
      }
      if (f.scope.measure) scope.measure = f.scope.measure
      if (f.scope.severity?.length) scope.severity = f.scope.severity
      const body = {
        name: f.name.trim(), description: f.description?.trim() || null, source: f.source,
        metric_name: f.source === 'metric' ? f.metric_name : null, aggregation: f.aggregation, scope,
        period: f.period, direction: f.direction, unit: f.unit || null,
        target: Number(f.target), amber: Number(f.amber), red: Number(f.red),
        targets: f.targets.map((t) => ({ start: t.start, end: t.end || null, target: Number(t.target),
          amber: Number(t.amber), red: Number(t.red) })),
      }
      if (initial?.id) await api.put(`/kpis/${initial.id}`, body)
      else await api.post('/kpis', body)
      toast.success(initial?.id ? 'KPI saved' : 'KPI created')
      onSaved()
    } catch (e) {
      toast.error('Could not save the KPI', detail(e))
    } finally { setBusy(false) }
  }

  const ok = orderOk(f.direction, f.target, f.amber, f.red)
  const hint = f.direction === 'higher' ? 'Higher is better: target ≥ amber ≥ red.' : 'Lower is better: target ≤ amber ≤ red.'

  return (
    <Modal open onClose={onClose} size="xl" icon={Target} title={initial?.id ? 'Edit KPI' : 'New KPI'}
      footer={<>
        <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={!f.name.trim() || !ok}>Save</Button>
      </>}>
      <div className="flex flex-col gap-3">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <TextField label="Name" required maxLength={120} value={f.name} onChange={(e) => set('name', e.target.value)} />
          <TextField label="Description" maxLength={2000} value={f.description || ''} onChange={(e) => set('description', e.target.value)} />
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <SelectField label="Source" value={f.source} onChange={(e) => set('source', e.target.value)}>
            {SOURCES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </SelectField>
          {f.source === 'metric' ? (
            <SelectField label="Metric" value={f.metric_name || ''} onChange={(e) => set('metric_name', e.target.value)}>
              {!METRICS.includes(f.metric_name) && f.metric_name && <option>{f.metric_name}</option>}
              {METRICS.map((m) => <option key={m} value={m}>{m}</option>)}
            </SelectField>
          ) : f.source === 'devices' ? (
            <SelectField label="Measure" value={f.scope.measure || ''} onChange={(e) => setScope('measure', e.target.value)}>
              <option value="">Up %</option><option value="up_count">Up count</option>
              <option value="down_count">Down count</option><option value="total">Total</option>
            </SelectField>
          ) : <div />}
          <SelectField label="Aggregation" value={f.aggregation} onChange={(e) => set('aggregation', e.target.value)}>
            {AGGREGATIONS.map((a) => <option key={a}>{a}</option>)}
          </SelectField>
          <SelectField label="Period" value={f.period} onChange={(e) => set('period', e.target.value)}
            help="Calendar periods in IST">
            {PERIODS.map((p) => <option key={p}>{p}</option>)}
          </SelectField>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
          <SelectField label="Direction" value={f.direction} onChange={(e) => set('direction', e.target.value)}>
            <option value="higher">Higher is better</option><option value="lower">Lower is better</option>
          </SelectField>
          <TextField label="Unit" maxLength={16} value={f.unit || ''} onChange={(e) => set('unit', e.target.value)} />
          <TextField label="Target (green)" type="number" value={f.target} onChange={(e) => set('target', e.target.value)} />
          <TextField label="Amber" type="number" value={f.amber} onChange={(e) => set('amber', e.target.value)} />
          <TextField label="Red" type="number" value={f.red} onChange={(e) => set('red', e.target.value)} />
        </div>
        <p className={ok ? 'ui-help m-0' : 'ui-error-text m-0'}>{hint} {ok ? '' : 'The values are out of order.'}</p>

        <div>
          <span className="ui-label">Scope</span>
          <p className="ui-help m-0 mb-1">Leave blank to cover every device you can see.</p>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
            {SCOPE_KEYS.map((s) => (
              <TextField key={s.key} label={s.label} type={s.num ? 'number' : 'text'}
                value={Array.isArray(f.scope[s.key]) ? f.scope[s.key].join(',') : f.scope[s.key] ?? ''}
                onChange={(e) => setScope(s.key, e.target.value)} />
            ))}
          </div>
          {f.source === 'alarms' && (
            <div className="flex flex-wrap gap-3 mt-2">
              {['critical', 'major', 'minor', 'warning', 'info'].map((sv) => (
                <label key={sv} className="flex items-center gap-1.5 text-[12.5px]">
                  <input type="checkbox" className="ui-check" checked={(f.scope.severity || []).includes(sv)}
                    onChange={(e) => setScope('severity', e.target.checked ? [...(f.scope.severity || []), sv]
                      : (f.scope.severity || []).filter((x) => x !== sv))} />{sv}
                </label>
              ))}
            </div>
          )}
        </div>

        <div>
          <div className="flex items-center justify-between">
            <span className="ui-label">Period-bound targets</span>
            <Button size="sm" variant="ghost" icon={Plus} disabled={f.targets.length >= 50}
              onClick={() => set('targets', [...f.targets, { start: '', end: '', target: f.target, amber: f.amber, red: f.red }])}>
              Add override</Button>
          </div>
          <p className="ui-help m-0">Replace the default thresholds between two dates (inclusive; leave the end blank for open-ended). Ranges must not overlap.</p>
          {f.targets.map((t, i) => (
            <div key={i} className="grid grid-cols-6 gap-2 mt-1.5 items-end">
              <TextField label="From" type="date" value={t.start} onChange={(e) => setT(i, 'start', e.target.value)} />
              <TextField label="To" type="date" value={t.end || ''} onChange={(e) => setT(i, 'end', e.target.value)} />
              <TextField label="Target" type="number" value={t.target} onChange={(e) => setT(i, 'target', e.target.value)}
                error={orderOk(f.direction, t.target, t.amber, t.red) ? undefined : 'Out of order'} />
              <TextField label="Amber" type="number" value={t.amber} onChange={(e) => setT(i, 'amber', e.target.value)} />
              <TextField label="Red" type="number" value={t.red} onChange={(e) => setT(i, 'red', e.target.value)} />
              <Button variant="ghost" icon={Trash2} aria-label="Remove override"
                onClick={() => set('targets', f.targets.filter((_, j) => j !== i))}>Remove</Button>
            </div>
          ))}
        </div>
      </div>
    </Modal>
  )
}

export default function Kpis() {
  const { user } = useAuth()
  const toast = useToast()
  const [card, setCard] = useState(null)
  const [defs, setDefs] = useState([])
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const canWrite = ['admin', 'operator'].includes(user?.role)

  const load = useCallback(() => {
    Promise.all([api.get('/kpis/scorecard'), api.get('/kpis')])
      .then(([s, d]) => { setCard(s.data); setDefs(d.data || []); setError(null) })
      .catch((e) => setError(detail(e)))
  }, [])
  useEffect(() => { load() }, [load])

  const remove = async () => {
    try {
      await api.delete(`/kpis/${deleting.id}`)
      toast.success('KPI deleted')
      setDeleting(null)
      load()
    } catch (e) { toast.error('Could not delete', detail(e)) }
  }

  const byId = Object.fromEntries(defs.map((d) => [d.id, d]))
  const zones = card?.zones || {}

  return (
    <div className="anim-fade-up">
      <PageHeader title="KPIs" subtitle="Key performance indicators judged against period-bound targets (IST periods)"
        actions={canWrite && <Button variant="primary" icon={Plus} onClick={() => setEditing({})}>New KPI</Button>} />
      {error ? <ErrorState description={error} onRetry={load} /> : !card ? <TableSkeleton rows={5} /> : <>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
          <MetricCard label="Green" value={zones.green ?? 0} />
          <MetricCard label="Amber" value={zones.amber ?? 0} />
          <MetricCard label="Red" value={zones.red ?? 0} />
          <MetricCard label="No data" value={zones.unknown ?? 0} />
        </div>
        {card.kpis.length === 0 ? (
          <EmptyState icon={Target} title="No KPIs defined"
            description={canWrite ? 'Define a KPI, e.g. monthly core availability ≥ 99.9 %.' : 'An admin or operator can define KPIs.'} />
        ) : (
          <TableContainer>
            <table className="ui-table w-full">
              <thead><tr>
                <th>KPI</th><th>Status</th><th>Value</th><th>Target</th><th>Period</th><th>Previous period</th><th aria-label="Actions" />
              </tr></thead>
              <tbody>
                {card.kpis.map((k) => {
                  const d = byId[k.kpi_id]
                  const canEdit = canWrite && d
                  return (
                    <tr key={k.kpi_id}>
                      <td>
                        <div className="font-medium">{k.name}</div>
                        <div className="ui-meta">{k.source}{d?.metric_name ? ` · ${d.metric_name}` : ''} · {d?.aggregation} · {k.direction === 'higher' ? 'higher is better' : 'lower is better'}</div>
                      </td>
                      <td><ZoneBadge zone={k.zone} /></td>
                      <td className="ui-num">{fmtValue(k.value, k.unit)}<div className="ui-meta">{k.samples ?? 0} sample(s)</div></td>
                      <td className="ui-num">{fmtValue(k.target, k.unit)}
                        <div className="ui-meta">amber {fmtValue(k.amber, k.unit)} · red {fmtValue(k.red, k.unit)}{k.override ? ' · override' : ''}</div></td>
                      <td>This {k.period}<div className="ui-meta">{fmtDate(k.period_start)} – now</div></td>
                      <td>
                        {k.previous?.value == null ? <span className="ui-meta">—</span> : <>
                          <span className="ui-num">{fmtValue(k.previous.value, k.unit)}</span> <ZoneBadge zone={k.previous.zone} />
                        </>}
                        <div className="ui-meta">{fmtDate(k.previous?.start)} – {fmtDate(k.previous?.end)}</div>
                      </td>
                      <td>
                        {canEdit && <ActionMenu items={[
                          { label: 'Edit', icon: Pencil, onSelect: () => setEditing(d) },
                          { label: 'Delete', icon: Trash2, danger: true, onSelect: () => setDeleting(d) },
                        ]} />}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </TableContainer>
        )}
      </>}
      {editing && <KpiForm initial={editing.id ? editing : null} onClose={() => setEditing(null)}
        onSaved={() => { setEditing(null); load() }} />}
      <ConfirmDialog open={Boolean(deleting)} onClose={() => setDeleting(null)} onConfirm={remove}
        title="Delete KPI?" confirmLabel="Delete"
        message={`“${deleting?.name}” will be removed. Dashboard widgets that show it will report an error.`} />
    </div>
  )
}

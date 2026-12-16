import { useEffect, useMemo, useState } from 'react'
import { LayoutGrid, Plus, Trash2 } from 'lucide-react'
import api from '../../api'
import { Button, Modal, SelectField, TextField, friendlyError } from '../ui'
import {
  AGGREGATIONS, GROUP_BY, LEVELS, METRICS, OPS, PERIODS, QOS_METRICS, SOURCES, WIDGET_TYPES,
} from './constants'
import WidgetView from './WidgetView'
import { DEFAULT_SIZE, blankWidget } from './layout'

const MEASURES = {
  devices: ['up_pct', 'up_count', 'down_count', 'total'],
  qos: ['failing'],
}
const SEVERITIES = ['critical', 'major', 'minor', 'warning', 'info']

const clean = (cfg) => {
  const out = {}
  for (const [k, v] of Object.entries(cfg)) {
    if (v === '' || v == null || (Array.isArray(v) && !v.length)) continue
    out[k] = v
  }
  return out
}

/** Add or edit a widget, with a live preview of what it will show. */
export default function WidgetEditor({ open, initial, onClose, onSave, kpis = [] }) {
  const [w, setW] = useState(() => initial || blankWidget())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [preview, setPreview] = useState(null)

  const cfg = useMemo(() => w.config || {}, [w.config])
  const setCfg = (k, v) => setW((p) => ({ ...p, config: { ...p.config, [k]: v } }))
  const setType = (type) => setW((p) => {
    const [dw, dh] = DEFAULT_SIZE[type] || [p.w, p.h]
    const src = type === 'alarms' ? 'alarms' : type === 'kpi' ? 'kpi' : type === 'map' ? 'devices' : p.config.source
    return { ...p, type, ...(p.id ? {} : { w: dw, h: dh }), config: { ...p.config, source: src } }
  })

  const body = useMemo(() => ({ type: w.type, config: clean(cfg) }), [w.type, cfg])
  const bodyKey = JSON.stringify(body)

  useEffect(() => {
    if (!open) return undefined
    let stop = false
    const t = setTimeout(() => {
      api.post('/dashboards/widget-data', JSON.parse(bodyKey))
        .then((r) => { if (!stop) setPreview(r.data) })
        .catch((e) => { if (!stop) setPreview({ kind: 'error', error: e?.response?.data?.detail?.toString() || friendlyError(e) }) })
    }, 450)
    return () => { stop = true; clearTimeout(t) }
  }, [bodyKey, open])

  const thresholds = cfg.thresholds || []
  const setTh = (i, k, v) => setCfg('thresholds', thresholds.map((t, j) => (j === i ? { ...t, [k]: v } : t)))

  const save = async () => {
    if (!w.title.trim()) { setError('Give the widget a title.'); return }
    setBusy(true)
    setError('')
    try {
      await onSave({ ...w, title: w.title.trim(), config: clean({
        ...cfg, thresholds: thresholds.filter((t) => t.value !== '' && t.value != null)
          .map((t) => ({ ...t, value: Number(t.value) })),
      }) })
    } catch (e) {
      const d = e?.response?.data?.detail
      setError(Array.isArray(d) ? d.map((x) => x.msg).join('; ') : d || friendlyError(e))
    } finally {
      setBusy(false)
    }
  }

  const src = cfg.source
  const showMetric = src === 'metric' || src === 'qos'
  const metricList = src === 'qos' ? QOS_METRICS : METRICS
  const isValue = ['tile', 'gauge'].includes(w.type)
  const isRows = ['table', 'bar', 'pie', 'topn'].includes(w.type)
  const num = (v) => (v === '' ? undefined : Number(v))

  return (
    <Modal open={open} onClose={onClose} size="xl" icon={LayoutGrid}
      title={initial?.id ? 'Edit widget' : 'Add a widget'}
      footer={<>
        {error && <span className="ui-error-text mr-auto">{error}</span>}
        <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" onClick={save} loading={busy}>{initial?.id ? 'Save widget' : 'Add widget'}</Button>
      </>}>
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
        <div className="flex flex-col gap-3">
          <div className="grid grid-cols-2 gap-3">
            <SelectField label="Type" value={w.type} onChange={(e) => setType(e.target.value)}>
              {WIDGET_TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
            </SelectField>
            <TextField label="Title" required maxLength={120} value={w.title}
              onChange={(e) => setW((p) => ({ ...p, title: e.target.value }))} />
          </div>
          {w.type === 'kpi' ? (
            <SelectField label="KPI" value={cfg.kpi_id ?? ''} onChange={(e) => setCfg('kpi_id', e.target.value ? Number(e.target.value) : undefined)}
              help={kpis.length ? undefined : 'No KPIs defined yet — create one on the KPIs page.'}>
              <option value="">Choose a KPI…</option>
              {kpis.map((k) => <option key={k.id} value={k.id}>{k.name}</option>)}
            </SelectField>
          ) : w.type !== 'map' && w.type !== 'alarms' && (
            <div className="grid grid-cols-2 gap-3">
              <SelectField label="Source" value={src || ''} onChange={(e) => setCfg('source', e.target.value)}>
                {SOURCES.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
              </SelectField>
              {showMetric ? (
                <SelectField label="Metric" value={cfg.metric || ''} onChange={(e) => setCfg('metric', e.target.value)}>
                  {!metricList.includes(cfg.metric) && cfg.metric && <option value={cfg.metric}>{cfg.metric}</option>}
                  {metricList.map((m) => <option key={m} value={m}>{m}</option>)}
                </SelectField>
              ) : MEASURES[src] ? (
                <SelectField label="Measure" value={cfg.measure || ''} onChange={(e) => setCfg('measure', e.target.value)}>
                  <option value="">Default</option>
                  {MEASURES[src].map((m) => <option key={m} value={m}>{m.replace('_', ' ')}</option>)}
                </SelectField>
              ) : <div />}
            </div>
          )}
          <div className="grid grid-cols-3 gap-3">
            {w.type !== 'kpi' && w.type !== 'map' && (
              <SelectField label="Aggregation" value={cfg.aggregation || ''} onChange={(e) => setCfg('aggregation', e.target.value)}>
                <option value="">Default</option>
                {AGGREGATIONS.map((a) => <option key={a} value={a}>{a}</option>)}
              </SelectField>
            )}
            <SelectField label="Period" value={cfg.period || ''} onChange={(e) => setCfg('period', e.target.value)}>
              <option value="">Default</option>
              {PERIODS.map((p) => <option key={p} value={p}>{p}</option>)}
            </SelectField>
            {w.type !== 'kpi' && w.type !== 'map' && (
              <SelectField label="Group by" value={cfg.group_by || ''} onChange={(e) => setCfg('group_by', e.target.value)}>
                <option value="">Default</option>
                {GROUP_BY.map((g) => <option key={g} value={g}>{g.replace('_', ' ')}</option>)}
              </SelectField>
            )}
          </div>
          {w.type !== 'kpi' && w.type !== 'map' && (
            <div className="grid grid-cols-3 gap-3">
              <TextField label="Sort by" value={cfg.sort || ''} placeholder="value" maxLength={40}
                onChange={(e) => setCfg('sort', e.target.value)} />
              <SelectField label="Order" value={cfg.order || ''} onChange={(e) => setCfg('order', e.target.value)}>
                <option value="">Default</option><option value="desc">Descending</option><option value="asc">Ascending</option>
              </SelectField>
              <TextField label="Limit" type="number" min={1} max={w.type === 'topn' ? 50 : ['line', 'area'].includes(w.type) ? 10 : 500}
                value={cfg.limit ?? ''} onChange={(e) => setCfg('limit', num(e.target.value))} />
            </div>
          )}
          {w.type !== 'kpi' && w.type !== 'map' && (
            <TextField label="Search" maxLength={100} value={cfg.search || ''} placeholder="Only rows whose name contains…"
              onChange={(e) => setCfg('search', e.target.value)} />
          )}
          {(w.type === 'alarms' || src === 'alarms') && (
            <div>
              <span className="ui-label">Severities</span>
              <div className="flex flex-wrap gap-3 mt-1">
                {SEVERITIES.map((s) => (
                  <label key={s} className="flex items-center gap-1.5 text-[12.5px] cursor-pointer">
                    <input type="checkbox" className="ui-check" checked={(cfg.severity || []).includes(s)}
                      onChange={(e) => setCfg('severity', e.target.checked
                        ? [...(cfg.severity || []), s] : (cfg.severity || []).filter((x) => x !== s))} />
                    {s}
                  </label>
                ))}
              </div>
            </div>
          )}
          {(isRows || w.type === 'alarms') && (
            <TextField label="Columns" value={(cfg.columns || []).join(', ')} placeholder="All — or e.g. label, value, vendor"
              help="Comma-separated column keys to keep; the name column is always shown."
              onChange={(e) => setCfg('columns', e.target.value.split(',').map((s) => s.trim()).filter(Boolean).slice(0, 20))} />
          )}
          {(isValue || w.type === 'kpi') && (
            <div className="grid grid-cols-2 gap-3">
              <TextField label="Gauge min" type="number" value={cfg.min ?? ''} onChange={(e) => setCfg('min', num(e.target.value))} />
              <TextField label="Gauge max" type="number" value={cfg.max ?? ''} onChange={(e) => setCfg('max', num(e.target.value))} />
            </div>
          )}
          {w.type !== 'kpi' && w.type !== 'map' && w.type !== 'alarms' && (
            <div>
              <div className="flex items-center justify-between">
                <span className="ui-label">Thresholds</span>
                <Button size="sm" variant="ghost" icon={Plus} disabled={thresholds.length >= 10}
                  onClick={() => setCfg('thresholds', [...thresholds, { op: 'gte', value: '', level: 'amber' }])}>Add</Button>
              </div>
              <p className="ui-help m-0">Checked in order; the first that matches colours the value.</p>
              {thresholds.map((t, i) => (
                <div key={i} className="flex items-center gap-2 mt-1.5">
                  <select className="ui-input" style={{ width: 70 }} value={t.op} onChange={(e) => setTh(i, 'op', e.target.value)} aria-label="Operator">
                    {OPS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
                  </select>
                  <input className="ui-input" type="number" style={{ width: 100 }} value={t.value} aria-label="Value"
                    onChange={(e) => setTh(i, 'value', e.target.value)} />
                  <select className="ui-input" style={{ width: 100 }} value={t.level} onChange={(e) => setTh(i, 'level', e.target.value)} aria-label="Level">
                    {LEVELS.map((l) => <option key={l} value={l}>{l}</option>)}
                  </select>
                  <button type="button" className="ui-btn-ghost" style={{ padding: 4, borderRadius: 4 }} aria-label="Remove threshold"
                    onClick={() => setCfg('thresholds', thresholds.filter((_, j) => j !== i))}><Trash2 size={14} /></button>
                </div>
              ))}
            </div>
          )}
        </div>
        <div className="flex flex-col gap-2">
          <span className="ui-label">Preview</span>
          <div className="card-glass" style={{ height: Math.max(220, Math.min(420, (w.h || 3) * 80)), padding: 10 }}>
            <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 6 }}>{w.title || 'Untitled widget'}</div>
            <div style={{ height: 'calc(100% - 26px)' }}><WidgetView type={w.type} data={preview} /></div>
          </div>
          <p className="ui-help m-0">Previewed without the dashboard&apos;s filters. Size it on the grid after saving.</p>
        </div>
      </div>
    </Modal>
  )
}

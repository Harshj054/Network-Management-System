import { useEffect, useRef, useState } from 'react'
import { Plus, Save, Workflow, X } from 'lucide-react'
import api from '../../api'
import {
  Button, Callout, IconButton, Modal, SelectField, Switch, TextField, Tag, friendlyError, useToast,
} from '../ui'
import { ChipSelect, KeyValueRows, ScopeFields } from './shared'
import { fromRows, scopeIdOut, toRows, useScopeOptions } from './constants'

/* Create or edit a rule-engine rule (Task 4.1, RFP #12 a–g), with a live
   preview of what it matches and what breaches now. */

const METRIC_COND = { kind: 'metric', metric: '', aggregate: 'avg', window_min: 5, op: '>', value: '', combine: 'each', objects: [] }
const ALARM_COND = { kind: 'alarm', sources: ['threshold'], metrics: '', min_severity: '', op: '>=', value: 1 }

function fromRule(r) {
  const c = r?.condition || {}
  const cond = c.kind === 'alarm'
    ? { ...ALARM_COND, sources: c.sources || ['threshold'], metrics: (c.metrics || []).join(', '),
        min_severity: c.min_severity || '', op: c.op, value: c.value }
    : { ...METRIC_COND, metric: c.metric || '', aggregate: c.aggregate || 'avg',
        window_min: Math.round((c.window_s || 300) / 60), op: c.op || '>', value: c.value ?? '',
        combine: c.combine || 'each', objects: toRows(c.objects) }
  return {
    name: r?.name || '', description: r?.description || '', enabled: r?.enabled ?? true,
    scope_type: r?.scope_type || 'all', scope_id: r?.scope_id ?? '',
    filters: (r?.device_filter || []).map((f) => ({ ...f, value: Array.isArray(f.value) ? f.value.join(', ') : (f.value ?? '') })),
    cond, repeat_n: r?.repeat_n ?? 1, repeat_m: r?.repeat_m ?? 1, severity: r?.severity || 'warning',
    raise_message: r?.raise_message || '', clear_message: r?.clear_message || '',
    evaluate_every_s: r?.evaluate_every_s ?? 60,
  }
}

function toBody(f) {
  const c = f.cond
  const condition = c.kind === 'alarm'
    ? { version: 1, kind: 'alarm', sources: c.sources,
        metrics: c.metrics.split(',').map((x) => x.trim()).filter(Boolean),
        ...(c.min_severity ? { min_severity: c.min_severity } : {}), op: c.op, value: Number(c.value) }
    : { version: 1, kind: 'metric', metric: c.metric.trim(), aggregate: c.aggregate,
        window_s: Math.round(Number(c.window_min) * 60), op: c.op, value: Number(c.value),
        combine: c.combine, objects: fromRows(c.objects) }
  return {
    name: f.name.trim() || 'preview', description: f.description.trim() || null, enabled: f.enabled,
    scope_type: f.scope_type, scope_id: scopeIdOut(f.scope_type, f.scope_id),
    device_filter: f.filters.filter((x) => x.field).map((x) => ({
      field: x.field, op: x.op,
      value: ['in', 'not_in'].includes(x.op) ? String(x.value).split(',').map((s) => s.trim()).filter(Boolean)
        : x.op === 'exists' ? null : x.value,
    })),
    condition, repeat_n: Number(f.repeat_n), repeat_m: Number(f.repeat_m), severity: f.severity,
    raise_message: f.raise_message.trim() || null, clear_message: f.clear_message.trim() || null,
    evaluate_every_s: Number(f.evaluate_every_s),
  }
}

function Preview({ body, valid }) {
  const [state, setState] = useState({ data: null, error: null, loading: false })
  const key = JSON.stringify(body)
  const seq = useRef(0)
  useEffect(() => {
    if (!valid) return undefined
    const n = ++seq.current
    const t = setTimeout(() => {
      setState((s) => ({ ...s, loading: true }))
      api.post('/rules/preview', body)
        .then((r) => { if (n === seq.current) setState({ data: r.data, error: null, loading: false }) })
        .catch((e) => { if (n === seq.current) setState({ data: null, error: friendlyError(e), loading: false }) })
    }, 600)
    return () => clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, valid])
  const d = state.data
  return (
    <div className="rounded-md p-3" style={{ border: '1px solid var(--border)', background: 'var(--bg-hover)' }}>
      <div className="flex items-center gap-2 mb-2">
        <span className="ui-label m-0">Preview</span>
        {state.loading && <span className="ui-meta">working…</span>}
      </div>
      {!valid ? <p className="ui-meta m-0">Complete the condition to see what it matches.</p>
        : state.error ? <Callout tone="danger">{state.error}</Callout>
          : !d ? <p className="ui-meta m-0">…</p> : (
            <>
              <p className="text-[12.5px] m-0 mb-2">
                <strong>{d.device_count}</strong> device{d.device_count === 1 ? '' : 's'} in scope ·{' '}
                <strong>{d.object_count}</strong> object{d.object_count === 1 ? '' : 's'} measured ·{' '}
                <strong style={{ color: d.breaching ? 'var(--danger)' : undefined }}>{d.breaching}</strong> breaching now
                {' '}· raises as <Tag>{d.severity}</Tag>
              </p>
              <p className="ui-meta m-0 mb-2">{d.condition}</p>
              {d.objects.length > 0 && (
                <div style={{ maxHeight: 220, overflow: 'auto' }}>
                  <table className="ui-table">
                    <thead><tr><th>Device</th><th>Object</th><th>Value</th><th>Samples</th><th /></tr></thead>
                    <tbody>
                      {d.objects.slice(0, 50).map((o, i) => (
                        <tr key={i}>
                          <td className="text-[12px]">{o.device || (o.labels?.link_group ? `Link group ${o.labels.link_group}` : 'Combined')}</td>
                          <td className="text-[12px] ui-cell-mono">{Object.values(o.labels || {}).join(' / ') || '—'}</td>
                          <td className="ui-num text-[12px]">{o.value == null ? '—' : Number(o.value).toFixed(2)}</td>
                          <td className="ui-num text-[12px]">{o.samples}</td>
                          <td>{o.breach ? <Tag tone="danger">breach</Tag> : <Tag tone="success">ok</Tag>}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
    </div>
  )
}

export default function RuleEditor({ rule, catalog, onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(() => fromRule(rule))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const opts = useScopeOptions(true)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const setCond = (k, v) => setForm((f) => ({ ...f, cond: { ...f.cond, [k]: v } }))
  const setFilter = (i, k, v) => set('filters', form.filters.map((x, j) => (j === i ? { ...x, [k]: v } : x)))
  const c = form.cond
  const condValid = c.kind === 'metric'
    ? Boolean(c.metric.trim()) && c.value !== '' && !Number.isNaN(Number(c.value)) && Number(c.window_min) >= 1
    : c.sources.length > 0 && c.value !== ''
  const scopeValid = ['all', 'critical'].includes(form.scope_type) || Boolean(form.scope_id)
  const body = toBody(form)
  const sevMap = catalog?.severity_map || { error: 'major', warning: 'warning', info: 'info' }

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the rule a name.')
    if (!scopeValid) return setError('Choose what the rule applies to.')
    if (!condValid) return setError('Complete the condition.')
    if (Number(form.repeat_m) < Number(form.repeat_n)) return setError('M (evaluations) must be at least N (breaches).')
    setBusy(true)
    try {
      if (rule) await api.put(`/rules/${rule.id}`, body)
      else await api.post('/rules', body)
      toast.success(rule ? 'Rule saved' : 'Rule created', 'It runs on its next evaluation.')
      onSaved?.()
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The rule could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open onClose={onClose} size="xl" icon={Workflow}
           title={rule ? `Edit “${rule.name}”` : 'New rule'}
           description="Scope, device filter, a condition over a time window, an N-of-M repeat counter, your own messages and a severity."
           footer={<>
             <Button variant="ghost" onClick={onClose}>Cancel</Button>
             <Button variant="primary" icon={Save} onClick={save} loading={busy}>{rule ? 'Save rule' : 'Create rule'}</Button>
           </>}>
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-2 gap-3">
          <TextField label="Name" required value={form.name} maxLength={120} onChange={(e) => set('name', e.target.value)} />
          <TextField label="Description" value={form.description} maxLength={2000} onChange={(e) => set('description', e.target.value)} />
        </div>

        <ScopeFields type={form.scope_type} id={form.scope_id} opts={opts}
                     types={['all', 'critical', 'group', 'branch', 'device', 'link_group']}
                     onChange={(t, id) => setForm((f) => ({ ...f, scope_type: t, scope_id: id }))} />

        <div>
          <div className="flex items-center gap-2 mb-1.5">
            <span className="ui-label m-0">Only devices where (all must hold)</span>
            <Button size="sm" variant="ghost" icon={Plus}
                    onClick={() => set('filters', [...form.filters, { field: 'vendor', op: 'eq', value: '' }])}>Add filter</Button>
          </div>
          {form.filters.length === 0 ? <p className="ui-meta m-0">No filter: every device in scope.</p> : (
            <div className="space-y-2">
              {form.filters.map((x, i) => (
                <div key={i} className="grid gap-2 items-end" style={{ gridTemplateColumns: '1.2fr 1fr 1.5fr 32px' }}>
                  <TextField label={i === 0 ? 'Field' : undefined} list="rule-device-fields" value={x.field}
                             onChange={(e) => setFilter(i, 'field', e.target.value)} placeholder="vendor or attributes.site" />
                  <SelectField label={i === 0 ? 'Test' : undefined} value={x.op} onChange={(e) => setFilter(i, 'op', e.target.value)}>
                    {(catalog?.filter_ops || ['eq']).map((o) => <option key={o} value={o}>{o.replace('_', ' ')}</option>)}
                  </SelectField>
                  <TextField label={i === 0 ? 'Value' : undefined} value={x.value} disabled={x.op === 'exists'}
                             placeholder={['in', 'not_in'].includes(x.op) ? 'a, b, c' : x.op === 'in_subnet' ? '10.0.0.0/8' : ''}
                             onChange={(e) => setFilter(i, 'value', e.target.value)} />
                  <IconButton icon={X} label="Remove filter" onClick={() => set('filters', form.filters.filter((_, j) => j !== i))} />
                </div>
              ))}
              <datalist id="rule-device-fields">
                {(catalog?.device_fields || []).map((f) => <option key={f} value={f} />)}
                <option value="attributes." />
              </datalist>
            </div>
          )}
        </div>

        <div className="rounded-md p-3 space-y-3" style={{ border: '1px solid var(--border)' }}>
          <SelectField label="Condition on" value={c.kind}
                       onChange={(e) => set('cond', e.target.value === 'alarm' ? { ...ALARM_COND } : { ...METRIC_COND })}>
            <option value="metric">A metric value over a window</option>
            <option value="alarm">The state of existing alarms</option>
          </SelectField>
          {c.kind === 'metric' ? (
            <>
              <div className="grid grid-cols-6 gap-2">
                <div className="col-span-2">
                  <TextField label="Metric" required list="rule-metrics" value={c.metric}
                             onChange={(e) => setCond('metric', e.target.value)} />
                  <datalist id="rule-metrics">{(catalog?.metrics || []).map((m) => <option key={m} value={m} />)}</datalist>
                </div>
                <SelectField label="Aggregate" value={c.aggregate} onChange={(e) => setCond('aggregate', e.target.value)}>
                  {(catalog?.aggregates || ['min', 'max', 'avg', 'last']).map((a) => <option key={a} value={a}>{a}</option>)}
                </SelectField>
                <TextField label="Window (min)" type="number" min={1} max={10080} value={c.window_min}
                           onChange={(e) => setCond('window_min', e.target.value)} />
                <SelectField label="Is" value={c.op} onChange={(e) => setCond('op', e.target.value)}>
                  {(catalog?.ops || ['>']).map((o) => <option key={o} value={o}>{o}</option>)}
                </SelectField>
                <TextField label="Value" type="number" step="any" value={c.value} onChange={(e) => setCond('value', e.target.value)} />
              </div>
              <div className="grid grid-cols-2 gap-3">
                <KeyValueRows label="Objects (label globs)" rows={c.objects} onChange={(v) => setCond('objects', v)}
                              keyLabel="Label" valueLabel="Pattern" keyPlaceholder="interface" valuePlaceholder="Gi0/*"
                              help="Narrow to interfaces, disks, cores… Empty: every object of the metric." />
                <SelectField label="Combine objects" value={c.combine} onChange={(e) => setCond('combine', e.target.value)}
                             help="Each object on its own, or one figure for all of them — e.g. the sum over the circuits of an aggregation link.">
                  {(catalog?.combines || ['each']).map((o) => <option key={o} value={o}>{o === 'each' ? 'each separately' : o}</option>)}
                </SelectField>
              </div>
              <p className="ui-help m-0">Windows up to 6 h read raw samples; longer ones read 5-minute summaries.</p>
            </>
          ) : (
            <div className="grid grid-cols-2 gap-3">
              <ChipSelect label="Alarm sources" options={(catalog?.alarm_sources || ['threshold'])}
                          value={c.sources} onChange={(v) => setCond('sources', v)} />
              <TextField label="Metrics (optional)" value={c.metrics} placeholder="cpu_utilization, memory_utilization"
                         onChange={(e) => setCond('metrics', e.target.value)} />
              <SelectField label="At least severity" value={c.min_severity} onChange={(e) => setCond('min_severity', e.target.value)}>
                <option value="">Any</option>
                {['critical', 'major', 'minor', 'warning'].map((s) => <option key={s} value={s}>{s}</option>)}
              </SelectField>
              <div className="grid grid-cols-2 gap-2">
                <SelectField label="Open alarms" value={c.op} onChange={(e) => setCond('op', e.target.value)}>
                  {(catalog?.ops || ['>=']).map((o) => <option key={o} value={o}>{o}</option>)}
                </SelectField>
                <TextField label="Count" type="number" min={0} value={c.value} onChange={(e) => setCond('value', e.target.value)} />
              </div>
            </div>
          )}
        </div>

        <div className="grid grid-cols-4 gap-3">
          <TextField label="Breaches (N)" type="number" min={1} max={60} value={form.repeat_n}
                     onChange={(e) => set('repeat_n', e.target.value)} />
          <TextField label="Of evaluations (M)" type="number" min={1} max={60} value={form.repeat_m}
                     onChange={(e) => set('repeat_m', e.target.value)} help="Fires at N breaches in the last M; clears below N." />
          <SelectField label="Severity" value={form.severity} onChange={(e) => set('severity', e.target.value)}
                       help={`Raised as ${sevMap[form.severity]}${form.severity === 'info' ? ' — shown here only, never an alarm' : ''}.`}>
            <option value="error">Error</option>
            <option value="warning">Warning</option>
            <option value="info">Information</option>
          </SelectField>
          <SelectField label="Evaluate every" value={form.evaluate_every_s} onChange={(e) => set('evaluate_every_s', e.target.value)}>
            {[30, 60, 120, 300, 600, 900, 1800, 3600].map((s) => <option key={s} value={s}>{s < 60 ? `${s} s` : `${s / 60} min`}</option>)}
          </SelectField>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <TextField label="Raise message" value={form.raise_message} maxLength={500}
                     placeholder={catalog?.default_raise} onChange={(e) => set('raise_message', e.target.value)} />
          <TextField label="Clear message" value={form.clear_message} maxLength={500}
                     placeholder={catalog?.default_clear} onChange={(e) => set('clear_message', e.target.value)} />
        </div>
        <p className="ui-help m-0">
          Placeholders: {(catalog?.placeholders || []).map((p) => `{${p}}`).join(' ')}
        </p>

        <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />

        <Preview body={body} valid={condValid && scopeValid} />
      </div>
    </Modal>
  )
}

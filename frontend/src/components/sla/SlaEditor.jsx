import { useEffect, useMemo, useState } from 'react'
import { Plus, Save, Target, X } from 'lucide-react'
import api from '../../api'
import { deviceName } from '../../utils/device'
import {
  Button, Callout, Checkbox, IconButton, Modal, SelectField, Switch, TextField, friendlyError, useToast,
} from '../ui'
import { WEEKDAYS } from '../maintenance/maintenance'

/* Create or edit an SLA definition (Task 3.2, admin). */

const BLANK = {
  name: '', description: '', enabled: true, scope_type: 'all', scope_id: '',
  period: 'month', calendar: '24x7', business_days: [0, 1, 2, 3, 4],
  business_start: '09:00', business_end: '18:00',
  availability_target_pct: '99.5', warning_budget_pct: 80,
  alarms_enabled: true, breach_severity: 'major', targets: [],
}

const hhmm = (t) => (t ? String(t).slice(0, 5) : '')

function fromSla(s) {
  return {
    name: s.name, description: s.description || '', enabled: s.enabled,
    scope_type: s.scope_type, scope_id: s.scope_id ?? '',
    period: s.period, calendar: s.calendar, business_days: s.business_days || [],
    business_start: hhmm(s.business_start), business_end: hhmm(s.business_end),
    availability_target_pct: s.availability_target_pct ?? '',
    warning_budget_pct: s.warning_budget_pct, alarms_enabled: s.alarms_enabled,
    breach_severity: s.breach_severity,
    targets: (s.targets || []).map(({ metric_name, comparator, target_value, required_pct }) => (
      { metric_name, comparator, target_value, required_pct })),
  }
}

function toBody(f) {
  return {
    name: f.name.trim(), description: f.description.trim() || null, enabled: f.enabled,
    scope_type: f.scope_type,
    scope_id: ['all', 'critical'].includes(f.scope_type) ? null : (f.scope_id ? Number(f.scope_id) : null),
    period: f.period, calendar: f.calendar, business_days: f.business_days,
    business_start: f.business_start, business_end: f.business_end,
    availability_target_pct: f.availability_target_pct === '' ? null : Number(f.availability_target_pct),
    warning_budget_pct: Number(f.warning_budget_pct),
    alarms_enabled: f.alarms_enabled, breach_severity: f.breach_severity,
    targets: f.targets.map((t) => ({
      metric_name: t.metric_name, comparator: t.comparator,
      target_value: Number(t.target_value), required_pct: Number(t.required_pct),
    })),
  }
}

export default function SlaEditor({ sla, onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(() => (sla ? fromSla(sla) : BLANK))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [catalog, setCatalog] = useState([])
  const [groups, setGroups] = useState([])
  const [devices, setDevices] = useState([])
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))

  useEffect(() => {
    api.get('/sla/catalog').then((r) => setCatalog(r.data?.metrics || [])).catch(() => {})
    api.get('/subnet-groups').then((r) => setGroups(r.data || [])).catch(() => {})
    api.get('/devices').then((r) => setDevices(r.data || [])).catch(() => {})
  }, [])
  const branches = useMemo(() => groups.flatMap((g) => (g.branches || []).map((b) => ({ ...b, group: g.name }))), [groups])
  const unit = (m) => catalog.find((c) => c.metric === m)?.unit || ''

  const setTarget = (i, k, v) => set('targets', form.targets.map((t, j) => (j === i ? { ...t, [k]: v } : t)))
  const addTarget = () => {
    const used = new Set(form.targets.map((t) => t.metric_name))
    const first = catalog.find((c) => !used.has(c.metric))
    if (!first) return
    set('targets', [...form.targets, {
      metric_name: first.metric, comparator: first.polarity_hint === 'falling' ? '>=' : '<=',
      target_value: '', required_pct: 95,
    }])
  }

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the SLA a name.')
    if (!['all', 'critical'].includes(form.scope_type) && !form.scope_id) return setError(`Choose the ${form.scope_type}.`)
    if (form.availability_target_pct === '' && !form.targets.length) {
      return setError('Set an availability target or at least one performance target.')
    }
    if (form.targets.some((t) => t.target_value === '' || Number.isNaN(Number(t.target_value)))) {
      return setError('Every performance target needs a value.')
    }
    setBusy(true)
    try {
      const body = toBody(form)
      const r = sla ? await api.put(`/sla/${sla.id}`, body) : await api.post('/sla', body)
      try {
        await api.post(`/sla/${r.data.id}/evaluate`)
      } catch {
        /* figures appear at the next scheduled run */
      }
      toast.success(sla ? 'SLA saved' : 'SLA created', 'Standings for this period have been worked out.')
      onSaved?.()
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The SLA could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open onClose={onClose} size="lg" icon={Target}
      title={sla ? `Edit “${sla.name}”` : 'New SLA'}
      description="An availability target and optional performance targets, measured over a week, month or quarter. Maintenance windows and unobserved time are left out."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon={Save} onClick={save} loading={busy}>{sla ? 'Save SLA' : 'Create SLA'}</Button>
        </>
      }
    >
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-2 gap-3">
          <TextField label="Name" required value={form.name} maxLength={120}
                     onChange={(e) => set('name', e.target.value)} placeholder="e.g. Branch routers 99.5%" />
          <TextField label="Description" value={form.description} maxLength={2000}
                     onChange={(e) => set('description', e.target.value)} placeholder="Contract or agreement it comes from" />
        </div>

        <div className="grid grid-cols-2 gap-3">
          <SelectField label="Applies to" value={form.scope_type}
                       onChange={(e) => setForm((f) => ({ ...f, scope_type: e.target.value, scope_id: '' }))}>
            <option value="all">Every device</option>
            <option value="critical">Critical devices</option>
            <option value="group">A group</option>
            <option value="branch">A branch</option>
            <option value="device">One device</option>
          </SelectField>
          {!['all', 'critical'].includes(form.scope_type) && (
            <SelectField label={form.scope_type === 'group' ? 'Group' : form.scope_type === 'branch' ? 'Branch' : 'Device'}
                         required value={form.scope_id} onChange={(e) => set('scope_id', e.target.value)}>
              <option value="">Choose…</option>
              {form.scope_type === 'group' && groups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
              {form.scope_type === 'branch' && branches.map((b) => <option key={b.id} value={b.id}>{b.group} › {b.name}</option>)}
              {form.scope_type === 'device' && devices.map((d) => <option key={d.id} value={d.id}>{deviceName(d)} ({d.ip_address})</option>)}
            </SelectField>
          )}
        </div>

        <div className="grid grid-cols-4 gap-3">
          <SelectField label="Period" value={form.period} onChange={(e) => set('period', e.target.value)}>
            <option value="week">Week (from Monday)</option>
            <option value="month">Calendar month</option>
            <option value="quarter">Quarter</option>
          </SelectField>
          <SelectField label="Hours counted" value={form.calendar} onChange={(e) => set('calendar', e.target.value)}>
            <option value="24x7">24 × 7</option>
            <option value="business">Business hours</option>
          </SelectField>
          {form.calendar === 'business' && (
            <>
              <TextField label="From (IST)" type="time" value={form.business_start}
                         onChange={(e) => set('business_start', e.target.value)} />
              <TextField label="To (IST)" type="time" value={form.business_end}
                         onChange={(e) => set('business_end', e.target.value)} />
            </>
          )}
        </div>
        {form.calendar === 'business' && (
          <div className="flex gap-3 flex-wrap">
            {WEEKDAYS.map((d, i) => (
              <Checkbox key={d} label={d} checked={form.business_days.includes(i)}
                        onChange={() => set('business_days', form.business_days.includes(i)
                          ? form.business_days.filter((x) => x !== i)
                          : [...form.business_days, i].sort())} />
            ))}
          </div>
        )}

        <div className="grid grid-cols-4 gap-3">
          <TextField label="Availability target %" type="number" step="0.001" min={0} max={100}
                     value={form.availability_target_pct} onChange={(e) => set('availability_target_pct', e.target.value)}
                     help="Empty: performance targets only." />
          <TextField label="Warn at % of budget" type="number" min={1} max={100}
                     value={form.warning_budget_pct} onChange={(e) => set('warning_budget_pct', e.target.value)}
                     help="Early warning when this much of the allowed downtime is used." />
          <SelectField label="Breach severity" value={form.breach_severity}
                       onChange={(e) => set('breach_severity', e.target.value)}>
            <option value="critical">Critical</option>
            <option value="major">Major</option>
            <option value="minor">Minor</option>
            <option value="warning">Warning</option>
          </SelectField>
          <div className="flex flex-col gap-2 pt-6">
            <Switch checked={form.alarms_enabled} onChange={(v) => set('alarms_enabled', v)} label="Raise alarms" />
            <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />
          </div>
        </div>

        <div>
          <div className="flex items-center gap-2 mb-1.5">
            <span className="ui-label m-0">Performance targets</span>
            <Button size="sm" variant="ghost" icon={Plus} onClick={addTarget}
                    disabled={form.targets.length >= Math.min(10, catalog.length)}>Add target</Button>
          </div>
          {form.targets.length === 0 ? (
            <p className="ui-meta m-0">None. Add one for latency, packet loss, utilisation or CPU.</p>
          ) : (
            <div className="space-y-2">
              {form.targets.map((t, i) => (
                <div key={i} className="grid gap-2 items-end" style={{ gridTemplateColumns: '2fr 90px 1fr 1fr 32px' }}>
                  <SelectField label={i === 0 ? 'Metric' : undefined} value={t.metric_name}
                               onChange={(e) => setTarget(i, 'metric_name', e.target.value)}>
                    {catalog.map((c) => (
                      <option key={c.metric} value={c.metric}
                              disabled={c.metric !== t.metric_name && form.targets.some((x) => x.metric_name === c.metric)}>
                        {c.label}
                      </option>
                    ))}
                  </SelectField>
                  <SelectField label={i === 0 ? 'Must be' : undefined} value={t.comparator}
                               onChange={(e) => setTarget(i, 'comparator', e.target.value)}>
                    <option value="<=">≤</option>
                    <option value=">=">≥</option>
                  </SelectField>
                  <TextField label={i === 0 ? `Value ${unit(t.metric_name) ? `(${unit(t.metric_name)})` : ''}` : undefined}
                             type="number" step="any" value={t.target_value}
                             onChange={(e) => setTarget(i, 'target_value', e.target.value)} />
                  <TextField label={i === 0 ? '% of intervals' : undefined} type="number" step="0.1" min={0} max={100}
                             value={t.required_pct} onChange={(e) => setTarget(i, 'required_pct', e.target.value)} />
                  <IconButton icon={X} label="Remove target"
                              onClick={() => set('targets', form.targets.filter((_, j) => j !== i))} />
                </div>
              ))}
              <p className="ui-help m-0">Measured on 5-minute intervals; per-interface and per-disk metrics count the worst object of each device.</p>
            </div>
          )}
        </div>
      </div>
    </Modal>
  )
}

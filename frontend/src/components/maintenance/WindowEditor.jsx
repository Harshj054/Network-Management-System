import { useEffect, useMemo, useState } from 'react'
import { CalendarClock, Save } from 'lucide-react'
import api from '../../api'
import { deviceName } from '../../utils/device'
import {
  Callout, Checkbox, Modal, SearchInput, SelectField, Switch, TextField, Button, friendlyError, useToast,
} from '../ui'
import { useMaintenance } from '../../context/MaintenanceContext'
import { WEEKDAYS, WINDOW_COMPONENTS, asIst, fmtSpan, toIstLocal } from './maintenance'

/* Create or edit a maintenance window (Task 3.1). Operators schedule windows
   for devices they may change; group, branch and estate-wide windows are for
   administrators (the API enforces both). */

function nextHourLocal() {
  const d = new Date(Date.now() + 3600_000)
  d.setMinutes(0, 0, 0)
  return toIstLocal(d.toISOString())
}

function blank(deviceIds) {
  return {
    name: '', reason: '', description: '', enabled: true,
    scope_type: 'device', scope_ids: deviceIds || [],
    whole: true, components: [],
    suppress_polling: true, suppress_alarms: true, pause_sla: true,
    starts_at: nextHourLocal(), dur_h: 2, dur_m: 0,
    recurrence: 'none', interval: 1, weekdays: [], month_day: '',
    end_mode: 'never', until_date: '', occurrence_count: '',
  }
}

function fromWindow(w) {
  return {
    name: w.name, reason: w.reason || '', description: w.description || '', enabled: w.enabled,
    scope_type: w.scope_type, scope_ids: w.scope_ids || [],
    whole: !w.components?.length, components: w.components || [],
    suppress_polling: w.suppress_polling, suppress_alarms: w.suppress_alarms, pause_sla: w.pause_sla,
    starts_at: toIstLocal(w.starts_at),
    dur_h: Math.floor(w.duration_minutes / 60), dur_m: w.duration_minutes % 60,
    recurrence: w.recurrence, interval: w.interval || 1, weekdays: w.weekdays || [],
    month_day: w.month_day ?? '',
    end_mode: w.until_date ? 'date' : w.occurrence_count ? 'count' : 'never',
    until_date: w.until_date || '', occurrence_count: w.occurrence_count || '',
  }
}

function toBody(f) {
  const recurring = f.recurrence !== 'none'
  return {
    name: f.name.trim(), reason: f.reason.trim() || null, description: f.description.trim() || null,
    enabled: f.enabled,
    scope_type: f.scope_type, scope_ids: f.scope_type === 'all' ? null : f.scope_ids.map(Number),
    components: f.whole ? null : f.components,
    suppress_polling: f.suppress_polling, suppress_alarms: f.suppress_alarms, pause_sla: f.pause_sla,
    starts_at: asIst(f.starts_at),
    duration_minutes: Number(f.dur_h || 0) * 60 + Number(f.dur_m || 0),
    recurrence: f.recurrence, interval: recurring ? Number(f.interval || 1) : 1,
    weekdays: f.recurrence === 'weekly' && f.weekdays.length ? f.weekdays : null,
    month_day: f.recurrence === 'monthly' && f.month_day !== '' ? Number(f.month_day) : null,
    until_date: recurring && f.end_mode === 'date' && f.until_date ? f.until_date : null,
    occurrence_count: recurring && f.end_mode === 'count' && f.occurrence_count ? Number(f.occurrence_count) : null,
    timezone: 'Asia/Kolkata',
  }
}

const toggle = (list, v) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v])

function MultiPick({ items, selected, onChange, label, empty }) {
  const [q, setQ] = useState('')
  const shown = useMemo(() => {
    const s = q.trim().toLowerCase()
    return items.filter((i) => !s || i.label.toLowerCase().includes(s) || (i.sub || '').toLowerCase().includes(s)).slice(0, 300)
  }, [items, q])
  const sel = new Set(selected.map(String))
  return (
    <div>
      <div className="flex items-center gap-2 mb-1.5">
        <span className="ui-label m-0">{label}</span>
        <span className="ui-meta">{selected.length} chosen</span>
      </div>
      <SearchInput value={q} onChange={setQ} placeholder="Filter…" />
      <div className="mt-1.5 overflow-auto rounded" style={{ maxHeight: 180, border: '1px solid var(--border)' }}>
        {shown.length === 0 ? <p className="ui-meta p-2">{empty}</p> : shown.map((i) => (
          <label key={i.id} className="flex items-center gap-2 px-2 py-1 text-[12.5px] cursor-pointer"
                 style={{ background: sel.has(String(i.id)) ? 'var(--accent-dim)' : undefined }}>
            <input type="checkbox" className="ui-check" checked={sel.has(String(i.id))}
                   onChange={() => onChange(toggle(selected.map(String), String(i.id)))} />
            <span className="truncate">{i.label}</span>
            {i.sub && <span className="ui-meta ml-auto shrink-0">{i.sub}</span>}
          </label>
        ))}
      </div>
    </div>
  )
}

export default function WindowEditor({ window: w, deviceIds, user, onClose, onSaved }) {
  const toast = useToast()
  const { reload } = useMaintenance()
  const isAdmin = user?.role === 'admin' && !user?.restricted
  const [form, setForm] = useState(() => (w ? fromWindow(w) : blank(deviceIds)))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [preview, setPreview] = useState(null)
  const [previewError, setPreviewError] = useState('')
  const [devices, setDevices] = useState([])
  const [groups, setGroups] = useState([])
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))

  useEffect(() => {
    api.get('/devices').then((r) => setDevices(r.data || [])).catch(() => {})
    if (isAdmin) api.get('/subnet-groups').then((r) => setGroups(r.data || [])).catch(() => {})
  }, [isAdmin])

  const body = useMemo(() => toBody(form), [form])
  const previewKey = JSON.stringify({ ...body, name: 'x', scope_type: 'all', scope_ids: null })

  useEffect(() => {
    const t = setTimeout(() => {
      if (!body.starts_at || body.duration_minutes < 1) return
      api.post('/maintenance/preview', JSON.parse(previewKey))
        .then((r) => { setPreview(r.data); setPreviewError('') })
        .catch((e) => { setPreview(null); setPreviewError(friendlyError(e, 'No preview for this schedule.')) })
    }, 400)
    return () => clearTimeout(t)
  }, [previewKey]) // eslint-disable-line react-hooks/exhaustive-deps

  const items = useMemo(() => {
    if (form.scope_type === 'device') {
      return devices.map((d) => ({ id: d.id, label: deviceName(d), sub: d.ip_address }))
    }
    if (form.scope_type === 'group') return groups.map((g) => ({ id: g.id, label: g.name, sub: `${g.device_count} devices` }))
    if (form.scope_type === 'branch') {
      return groups.flatMap((g) => (g.branches || []).map((b) => ({ id: b.id, label: `${g.name} › ${b.name}` })))
    }
    return []
  }, [form.scope_type, devices, groups])

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the window a name.')
    if (form.scope_type !== 'all' && !form.scope_ids.length) return setError(`Choose at least one ${form.scope_type}.`)
    if (!form.whole && !form.components.length) return setError('Choose the components the window covers, or the whole device.')
    if (body.duration_minutes < 1) return setError('The window must last at least a minute.')
    setBusy(true)
    try {
      if (w) await api.put(`/maintenance/${w.id}`, body)
      else await api.post('/maintenance', body)
      toast.success(w ? 'Maintenance window saved' : 'Maintenance window scheduled', preview?.schedule_text)
      reload()
      onSaved?.()
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The window could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  const recurring = form.recurrence !== 'none'

  return (
    <Modal
      open onClose={onClose} size="lg" icon={CalendarClock}
      title={w ? `Edit “${w.name}”` : 'Schedule maintenance'}
      description="While a window runs, the devices it covers are not polled, their alarms are held back and their SLA clock stops — whichever of those you choose."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon={Save} onClick={save} loading={busy}>{w ? 'Save window' : 'Schedule'}</Button>
        </>
      }
    >
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-2 gap-3">
          <TextField label="Name" required value={form.name} maxLength={120}
                     onChange={(e) => set('name', e.target.value)} placeholder="e.g. Core switch IOS upgrade" />
          <TextField label="Change ticket / reason" value={form.reason} maxLength={500}
                     onChange={(e) => set('reason', e.target.value)} placeholder="CHG-1042" />
        </div>
        <TextField label="Description" value={form.description} maxLength={2000}
                   onChange={(e) => set('description', e.target.value)} />

        <div className="grid grid-cols-2 gap-3 items-start">
          <SelectField label="Covers" value={form.scope_type}
                       onChange={(e) => setForm((f) => ({ ...f, scope_type: e.target.value, scope_ids: [] }))}
                       help={isAdmin ? undefined : 'Group, branch and estate-wide windows are for administrators.'}>
            <option value="device">Chosen devices</option>
            {isAdmin && <option value="group">Groups</option>}
            {isAdmin && <option value="branch">Branches</option>}
            {isAdmin && <option value="all">Every device</option>}
          </SelectField>
          <div>
            <span className="ui-label">What it pauses</span>
            <div className="flex flex-col gap-1.5">
              <Checkbox label="Polling" description="Jobs are skipped: no metrics, no state changes."
                        checked={form.suppress_polling} onChange={() => set('suppress_polling', !form.suppress_polling)} />
              <Checkbox label="Alarms" description="New and open alarms are held as suppressed."
                        checked={form.suppress_alarms} onChange={() => set('suppress_alarms', !form.suppress_alarms)} />
              <Checkbox label="SLA clock" description="Left out of availability and SLA figures."
                        checked={form.pause_sla} onChange={() => set('pause_sla', !form.pause_sla)} />
            </div>
          </div>
        </div>

        {form.scope_type !== 'all' && (
          <MultiPick items={items} selected={form.scope_ids} onChange={(v) => set('scope_ids', v)}
                     label={form.scope_type === 'device' ? 'Devices' : form.scope_type === 'group' ? 'Groups' : 'Branches'}
                     empty="Nothing matches." />
        )}

        <div>
          <span className="ui-label">Components</span>
          <div className="flex items-center gap-4 mb-2">
            <label className="flex items-center gap-1.5 text-[12.5px]">
              <input type="radio" checked={form.whole} onChange={() => set('whole', true)} /> Whole device
            </label>
            <label className="flex items-center gap-1.5 text-[12.5px]">
              <input type="radio" checked={!form.whole} onChange={() => set('whole', false)} /> Only some components
            </label>
          </div>
          {!form.whole && (
            <div className="flex flex-wrap gap-3">
              {WINDOW_COMPONENTS.map((c) => (
                <Checkbox key={c.key} label={c.label} checked={form.components.includes(c.key)}
                          onChange={() => set('components', toggle(form.components, c.key))} />
              ))}
            </div>
          )}
          {!form.whole && form.pause_sla && !form.components.includes('availability') && (
            <p className="ui-help mt-1">The SLA clock stops only when availability is part of the window (interfaces too, for link SLAs).</p>
          )}
        </div>

        <div className="grid grid-cols-4 gap-3">
          <TextField className="col-span-2" label="Starts (IST)" type="datetime-local" required value={form.starts_at}
                     onChange={(e) => set('starts_at', e.target.value)} />
          <TextField label="Hours" type="number" min={0} max={168} value={form.dur_h}
                     onChange={(e) => set('dur_h', e.target.value)} />
          <TextField label="Minutes" type="number" min={0} max={59} value={form.dur_m}
                     onChange={(e) => set('dur_m', e.target.value)} />
        </div>

        <div className="grid grid-cols-4 gap-3">
          <SelectField label="Repeats" value={form.recurrence} onChange={(e) => set('recurrence', e.target.value)}>
            <option value="none">Once</option>
            <option value="daily">Daily</option>
            <option value="weekly">Weekly</option>
            <option value="monthly">Monthly</option>
          </SelectField>
          {recurring && (
            <TextField label={`Every N ${form.recurrence === 'daily' ? 'days' : form.recurrence === 'weekly' ? 'weeks' : 'months'}`}
                       type="number" min={1} max={52} value={form.interval} onChange={(e) => set('interval', e.target.value)} />
          )}
          {form.recurrence === 'monthly' && (
            <SelectField label="On day" value={form.month_day} onChange={(e) => set('month_day', e.target.value)}>
              <option value="">Same day as the start</option>
              {Array.from({ length: 31 }, (_, i) => i + 1).map((d) => <option key={d} value={d}>{d}</option>)}
              <option value="-1">Last day of the month</option>
            </SelectField>
          )}
          {recurring && (
            <SelectField label="Ends" value={form.end_mode} onChange={(e) => set('end_mode', e.target.value)}>
              <option value="never">Never</option>
              <option value="date">On a date</option>
              <option value="count">After N times</option>
            </SelectField>
          )}
          {recurring && form.end_mode === 'date' && (
            <TextField label="Last date (IST)" type="date" value={form.until_date} onChange={(e) => set('until_date', e.target.value)} />
          )}
          {recurring && form.end_mode === 'count' && (
            <TextField label="Times" type="number" min={1} max={1000} value={form.occurrence_count}
                       onChange={(e) => set('occurrence_count', e.target.value)} />
          )}
        </div>
        {form.recurrence === 'weekly' && (
          <div className="flex gap-3 flex-wrap">
            {WEEKDAYS.map((d, i) => (
              <Checkbox key={d} label={d} checked={form.weekdays.includes(i)}
                        onChange={() => set('weekdays', toggle(form.weekdays, i).sort())} />
            ))}
            <span className="ui-help">None ticked: the start’s weekday.</span>
          </div>
        )}

        <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />

        <div className="rounded p-3" style={{ border: '1px solid var(--border)', background: 'var(--bg-hover)' }}>
          <p className="text-[12.5px] font-medium m-0 mb-1">Next occurrences</p>
          {previewError ? <p className="ui-meta m-0">{previewError}</p> : !preview ? <p className="ui-meta m-0">…</p> : (
            <>
              <p className="ui-meta m-0 mb-1">{preview.schedule_text}</p>
              {preview.occurrences.length === 0
                ? <p className="ui-meta m-0">None ahead.</p>
                : (
                  <ul className="m-0 pl-4 text-[12px] space-y-0.5">
                    {preview.occurrences.map((o) => <li key={o.starts_at} className="ui-num">{fmtSpan(o.starts_at, o.ends_at)}</li>)}
                  </ul>
                )}
            </>
          )}
        </div>
      </div>
    </Modal>
  )
}

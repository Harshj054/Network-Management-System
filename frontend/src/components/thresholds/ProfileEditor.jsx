import { useEffect, useMemo, useState } from 'react'
import { FlaskConical, Gauge, Plus, Save, Trash2 } from 'lucide-react'
import {
  CartesianGrid, Line, LineChart, ReferenceDot, ReferenceLine, ResponsiveContainer,
  Tooltip as RTooltip, XAxis, YAxis,
} from 'recharts'
import api from '../../api'
import { deviceName } from '../../utils/device'
import { ORG_TZ, fmtIst } from '../polling/polling'
import {
  Button, Callout, Card, IconButton, Modal, SelectField, SeverityBadge, SEVERITY_ORDER, SEVERITY_META,
  Switch, TextField, friendlyError, useToast,
} from '../ui'
import { fmtValue, metricMeta } from './thresholds'

const BLANK = (metric, polarity) => ({
  name: '', description: '', metric_name: metric || '', polarity: polarity || 'rising',
  set_message: '', reset_message: '', enabled: true,
  levels: [{ severity: 'major', set_value: '', reset_value: '' }],
})

function toForm(p) {
  return {
    name: p.name, description: p.description || '', metric_name: p.metric_name, polarity: p.polarity,
    set_message: p.set_message || '', reset_message: p.reset_message || '', enabled: p.enabled,
    levels: p.levels.map((l) => ({ severity: l.severity, set_value: l.set_value, reset_value: l.reset_value })),
  }
}

/** The same rules the server applies, as sentences, so the form can say
 *  what is wrong before saving. */
function levelProblems(polarity, levels) {
  const out = []
  const seen = new Set()
  for (const l of levels) {
    const name = SEVERITY_META[l.severity]?.label || l.severity
    if (seen.has(l.severity)) out.push(`${name} is listed twice`)
    seen.add(l.severity)
    if (l.set_value === '' || l.reset_value === '' || !Number.isFinite(Number(l.set_value)) || !Number.isFinite(Number(l.reset_value))) {
      out.push(`${name}: fill in both the set and the reset point`)
      continue
    }
    const s = Number(l.set_value); const r = Number(l.reset_value)
    if (polarity === 'rising' && r > s) out.push(`${name}: the reset point must not be above the set point`)
    if (polarity === 'falling' && r < s) out.push(`${name}: the reset point must not be below the set point`)
  }
  const ordered = [...levels].filter((l) => l.set_value !== '')
    .sort((a, b) => SEVERITY_ORDER.indexOf(a.severity) - SEVERITY_ORDER.indexOf(b.severity))
  for (let i = 0; i + 1 < ordered.length; i += 1) {
    const hi = ordered[i]; const lo = ordered[i + 1]
    const H = SEVERITY_META[hi.severity].label; const L = SEVERITY_META[lo.severity].label
    if (polarity === 'rising' && Number(hi.set_value) <= Number(lo.set_value)) out.push(`${H} must be set above ${L}`)
    if (polarity === 'falling' && Number(hi.set_value) >= Number(lo.set_value)) out.push(`${H} must be set below ${L}`)
  }
  return out
}

function toBody(f) {
  return {
    ...f,
    name: f.name.trim(),
    description: f.description.trim() || null,
    set_message: f.set_message.trim() || null,
    reset_message: f.reset_message.trim() || null,
    levels: f.levels.map((l) => ({ ...l, set_value: Number(l.set_value), reset_value: Number(l.reset_value) })),
  }
}

const istTick = (iso) => new Date(iso).toLocaleString('en-IN', {
  timeZone: ORG_TZ, hour: '2-digit', minute: '2-digit', hour12: false,
})

export function PreviewChart({ data }) {
  const pts = useMemo(() => (data?.points || []).map((p) => ({ at: p.at, value: p.value })), [data])
  if (!data) return null
  if (!pts.length) return <p className="ui-meta">No 5-minute data for this object in that window.</p>
  return (
    <div style={{ height: 220 }}>
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={pts} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="var(--border-subtle)" strokeDasharray="2 4" vertical={false} />
          <XAxis dataKey="at" stroke="var(--text-muted)" fontSize={10} tickLine={false} axisLine={false}
                 tickFormatter={istTick} minTickGap={48} />
          <YAxis stroke="var(--text-muted)" fontSize={10} tickLine={false} axisLine={false} width={48}
                 tickFormatter={(v) => fmtValue(v, data.unit === '%' ? '%' : '')} />
          <RTooltip
            contentStyle={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', fontSize: 12 }}
            labelFormatter={(v) => fmtIst(v)}
            formatter={(v) => [fmtValue(v, data.unit), 'Value']}
          />
          {data.levels.map((l) => (
            <ReferenceLine key={`s-${l.severity}`} y={l.set_value} stroke={SEVERITY_META[l.severity]?.bar} strokeWidth={1.5} />
          ))}
          {data.levels.map((l) => (
            <ReferenceLine key={`r-${l.severity}`} y={l.reset_value} stroke={SEVERITY_META[l.severity]?.bar}
                           strokeDasharray="4 4" strokeOpacity={0.6} />
          ))}
          <Line dataKey="value" type="monotone" dot={false} stroke="var(--accent)" strokeWidth={1.5} isAnimationActive={false} />
          {(data.events || []).map((e, i) => (
            <ReferenceDot key={i} x={e.at} y={e.value} r={4}
                          fill={e.kind === 'reset' ? 'var(--success)' : (SEVERITY_META[e.to]?.bar || 'var(--danger)')}
                          stroke="var(--bg-surface)" />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </div>
  )
}

function Preview({ form, catalog, problems }) {
  const meta = metricMeta(catalog, form.metric_name)
  const [devices, setDevices] = useState([])
  const [deviceId, setDeviceId] = useState('')
  const [targets, setTargets] = useState([])
  const [target, setTarget] = useState('')
  const [hours, setHours] = useState(24)
  const [busy, setBusy] = useState(false)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => { api.get('/devices').then((r) => setDevices(r.data || [])).catch(() => {}) }, [])
  useEffect(() => {
    if (!deviceId || !meta.label_kind) return undefined
    let cancelled = false
    api.get('/thresholds/effective', { params: { device_id: deviceId } })
      .then((r) => {
        if (cancelled) return
        const row = r.data.metrics.find((m) => m.metric === form.metric_name)
        const objs = (row?.objects || []).map((o) => o.target)
        setTargets(objs)
        setTarget((t) => (objs.includes(t) ? t : objs[0] || ''))
      })
      .catch(() => { if (!cancelled) setTargets([]) })
    return () => { cancelled = true }
  }, [deviceId, form.metric_name, meta.label_kind])

  const run = async () => {
    setError('')
    setBusy(true)
    try {
      const body = { device_id: Number(deviceId), hours, ...(meta.label_kind ? { target } : {}) }
      // Always the form as it stands, saved or not: that is what is being tried.
      body.profile = toBody({ ...form, name: form.name.trim() || 'preview' })
      const r = await api.post('/thresholds/preview', body)
      setData(r.data)
    } catch (err) {
      setData(null)
      setError(friendlyError(err, 'The preview could not be run.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card className="p-4">
      <div className="flex items-end gap-2 flex-wrap">
        <FlaskConical size={14} aria-hidden="true" className="mb-2" />
        <SelectField label="Try it on" value={deviceId} onChange={(e) => setDeviceId(e.target.value)} className="min-w-[220px]">
          <option value="">Choose a device…</option>
          {devices.map((d) => <option key={d.id} value={d.id}>{deviceName(d)} ({d.ip_address})</option>)}
        </SelectField>
        {meta.label_kind && (
          <SelectField label={meta.label_kind === 'mount' ? 'Mount' : 'Interface'} value={target}
                       onChange={(e) => setTarget(e.target.value)} className="min-w-[160px]">
            {targets.length === 0 && <option value="">None seen</option>}
            {targets.map((t) => <option key={t} value={t}>{t}</option>)}
          </SelectField>
        )}
        <SelectField label="Over" value={hours} onChange={(e) => setHours(Number(e.target.value))}>
          {[6, 24, 72, 168].map((h) => <option key={h} value={h}>Last {h < 48 ? `${h} h` : `${h / 24} days`}</option>)}
        </SelectField>
        <Button onClick={run} loading={busy} disabled={!deviceId || problems.length > 0 || (meta.label_kind && !target)}>
          Preview
        </Button>
      </div>
      {problems.length > 0 && <p className="ui-meta mt-2">Fix the levels above to preview.</p>}
      {error && <Callout tone="danger" className="mt-3">{error}</Callout>}
      {data && (
        <div className="mt-3">
          <p className="text-[12.5px] mb-2">
            Would have raised <strong>{data.raised}</strong> alarm{data.raised === 1 ? '' : 's'} with
            {' '}{data.events.length} change{data.events.length === 1 ? '' : 's'} over {data.points.length} five-minute averages.
          </p>
          <PreviewChart data={data} />
          {data.events.length > 0 && (
            <ul className="mt-2 space-y-1 text-[12px] max-h-40 overflow-auto">
              {data.events.map((e, i) => (
                <li key={i} className="flex items-center gap-2">
                  <span className="ui-num ui-meta" style={{ width: 150 }}>{fmtIst(e.at)}</span>
                  {e.kind === 'reset'
                    ? <span>Cleared from <SeverityBadge severity={e.from} /></span>
                    : e.kind === 'set'
                      ? <span>Raised <SeverityBadge severity={e.to} /></span>
                      : <span><SeverityBadge severity={e.from} /> → <SeverityBadge severity={e.to} /></span>}
                  <span className="ui-num">{fmtValue(e.value, data.unit)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Card>
  )
}

/**
 * Create or edit a threshold profile. `fixedMetric` locks the metric (the
 * device tab opens it for one metric).
 */
export default function ProfileEditor({ profile, initial, catalog, fixedMetric, onClose, onSaved, canPreview = true }) {
  const toast = useToast()
  const metrics = catalog?.metrics || []
  const [form, setForm] = useState(() => (profile || initial ? toForm(profile || initial)
    : BLANK(fixedMetric || metrics[0]?.metric, metricMeta(catalog, fixedMetric || metrics[0]?.metric).polarity_hint)))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const meta = metricMeta(catalog, form.metric_name)
  const problems = levelProblems(form.polarity, form.levels)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const setLevel = (i, k, v) => setForm((f) => ({ ...f, levels: f.levels.map((l, j) => (j === i ? { ...l, [k]: v } : l)) }))
  const unused = SEVERITY_ORDER.filter((s) => !form.levels.some((l) => l.severity === s))

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the profile a name.')
    if (problems.length) return setError(problems[0])
    setBusy(true)
    try {
      const body = toBody(form)
      const r = profile
        ? await api.put(`/thresholds/profiles/${profile.id}`, body)
        : await api.post('/thresholds/profiles', body)
      toast.success(profile ? 'Profile saved' : 'Profile created',
        profile?.used_by ? `Applies to ${profile.used_by} binding${profile.used_by === 1 ? '' : 's'} within a poll cycle.` : undefined)
      onSaved?.(r.data)
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The profile could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open onClose={onClose} size="lg" icon={Gauge}
      title={profile ? `Edit “${profile.name}”` : 'New threshold profile'}
      description="A named set of levels for one metric. Bind it globally, to a group, a branch, a device or one interface or disk."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon={Save} onClick={save} loading={busy}>{profile ? 'Save profile' : 'Create profile'}</Button>
        </>
      }
    >
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-2 gap-3">
          <TextField label="Name" required maxLength={100} value={form.name} onChange={(e) => set('name', e.target.value)}
                     placeholder="e.g. Core router CPU" />
          <SelectField label="Metric" required value={form.metric_name} disabled={Boolean(profile) || Boolean(fixedMetric)}
                       help={profile ? 'Fixed once created.' : meta.note || undefined}
                       onChange={(e) => {
                         const m = e.target.value
                         setForm((f) => ({ ...f, metric_name: m, polarity: metricMeta(catalog, m).polarity_hint || 'rising' }))
                       }}>
            {metrics.map((m) => (
              <option key={m.metric} value={m.metric}>
                {m.label}{m.unit ? ` (${m.unit})` : ''}{m.label_kind ? ` · per ${m.label_kind}` : ''}
              </option>
            ))}
          </SelectField>
        </div>
        <TextField label="Description" value={form.description} onChange={(e) => set('description', e.target.value)} />

        <div className="flex items-center gap-4 flex-wrap">
          <SelectField label="Alarm when the value" value={form.polarity} onChange={(e) => set('polarity', e.target.value)}>
            <option value="rising">Rises to the set point or above</option>
            <option value="falling">Falls to the set point or below</option>
          </SelectField>
          <div className="mt-5"><Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" /></div>
        </div>

        <div>
          <span className="ui-label">Levels</span>
          <p className="ui-help mb-2">
            Raised at the set point, cleared only once past the reset point — the gap stops a value hovering at the limit from flapping.
          </p>
          <table className="ui-table">
            <thead>
              <tr>
                <th scope="col" style={{ width: 150 }}>Severity</th>
                <th scope="col">Set at{meta.unit ? ` (${meta.unit})` : ''}</th>
                <th scope="col">Clear at{meta.unit ? ` (${meta.unit})` : ''}</th>
                <th scope="col" style={{ width: 40 }}><span className="sr-only">Remove</span></th>
              </tr>
            </thead>
            <tbody>
              {form.levels.map((l, i) => (
                <tr key={i}>
                  <td>
                    <select className="ui-select" value={l.severity} aria-label="Severity"
                            onChange={(e) => setLevel(i, 'severity', e.target.value)}
                            style={{ color: SEVERITY_META[l.severity]?.fg }}>
                      {SEVERITY_ORDER.map((s) => <option key={s} value={s}>{SEVERITY_META[s].label}</option>)}
                    </select>
                  </td>
                  <td>
                    <input className="ui-input" type="number" step="any" value={l.set_value} aria-label="Set point"
                           onChange={(e) => setLevel(i, 'set_value', e.target.value)} />
                  </td>
                  <td>
                    <input className="ui-input" type="number" step="any" value={l.reset_value} aria-label="Reset point"
                           onChange={(e) => setLevel(i, 'reset_value', e.target.value)} />
                  </td>
                  <td>
                    {form.levels.length > 1 && (
                      <IconButton icon={Trash2} label="Remove level"
                                  onClick={() => set('levels', form.levels.filter((_, j) => j !== i))} />
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {unused.length > 0 && (
            <Button size="sm" variant="ghost" icon={Plus} className="mt-2"
                    onClick={() => set('levels', [...form.levels, { severity: unused[0], set_value: '', reset_value: '' }])}>
              Add level
            </Button>
          )}
          {problems.length > 0 && (
            <ul className="mt-2 text-[12px]" style={{ color: 'var(--warning)' }}>
              {problems.map((p) => <li key={p}>{p}</li>)}
            </ul>
          )}
        </div>

        <div className="grid grid-cols-2 gap-3">
          <TextField label="Raise message" maxLength={500} value={form.set_message}
                     onChange={(e) => set('set_message', e.target.value)}
                     placeholder="{device}: {metric} {value}{unit} (≥ {set})" />
          <TextField label="Clear message" maxLength={500} value={form.reset_message}
                     onChange={(e) => set('reset_message', e.target.value)}
                     placeholder="{device}: {metric} back to {value}{unit}" />
        </div>
        {catalog?.placeholders?.length > 0 && (
          <p className="ui-help -mt-2">
            Placeholders: {catalog.placeholders.map((p) => <code key={p} className="mr-1.5">{`{${p}}`}</code>)}
            Empty uses the built-in wording.
          </p>
        )}

        {canPreview && <Preview form={form} catalog={catalog} problems={problems} />}
      </div>
    </Modal>
  )
}

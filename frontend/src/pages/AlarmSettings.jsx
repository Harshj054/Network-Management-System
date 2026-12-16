import { useCallback, useEffect, useMemo, useState } from 'react'
import { BellOff, FlaskConical, Pencil, Plus, Save, Timer, Trash2, Waves } from 'lucide-react'
import api from '../api'
import { deviceName } from '../utils/device'
import { fmtIst, ORG_TZ } from '../components/polling/polling'
import {
  ActionMenu, Button, Callout, Card, CardHeader, Checkbox, ConfirmDialog, EmptyState, ErrorState,
  Modal, PanelSkeleton, SelectField, SeverityBadge, SEVERITY_ORDER, SEVERITY_META, Switch,
  TableContainer, TableFooter, TableSkeleton, Tag, TextField, friendlyError, useToast,
} from '../components/ui'

/* Alarm pipeline settings (admin): suppression rules, raise/clear holds,
   flood limits and parent correlation. Shown as a tab of the Alert centre. */

const SOURCE_OPTIONS = [
  { key: 'threshold', label: 'Threshold' },
  { key: 'availability', label: 'Availability' },
  { key: 'syslog', label: 'Syslog' },
  { key: 'rule', label: 'Legacy rule' },
  { key: 'trap', label: 'SNMP trap' },
  { key: 'flood', label: 'Flood summary' },
]
const SOURCE_LABEL = Object.fromEntries(SOURCE_OPTIONS.map((s) => [s.key, s.label]))

/* datetime-local has no timezone; the form is in IST, so the offset is ours. */
const asIst = (v) => (v ? `${v}:00+05:30` : null)
function toIstLocal(iso) {
  if (!iso) return ''
  // sv-SE formats as "YYYY-MM-DD HH:mm:ss", which datetime-local nearly accepts.
  return new Date(iso).toLocaleString('sv-SE', { timeZone: ORG_TZ, hour12: false }).slice(0, 16).replace(' ', 'T')
}

function toggleIn(list, v) {
  const l = list || []
  return l.includes(v) ? l.filter((x) => x !== v) : [...l, v]
}

const BLANK_RULE = {
  name: '', enabled: true, scope_type: 'all', scope_id: null, severities: [], sources: [],
  metric_names: '', message_regex: '', starts_at: '', ends_at: '', action: 'suppress', comment: '',
}

function ruleToForm(r) {
  return {
    name: r.name, enabled: r.enabled, scope_type: r.scope_type, scope_id: r.scope_id,
    severities: r.severities || [], sources: r.sources || [],
    metric_names: (r.metric_names || []).join(', '), message_regex: r.message_regex || '',
    starts_at: toIstLocal(r.starts_at), ends_at: toIstLocal(r.ends_at),
    action: r.action, comment: r.comment || '',
  }
}

function formToBody(f) {
  return {
    name: f.name.trim(), enabled: f.enabled, scope_type: f.scope_type,
    scope_id: f.scope_type === 'all' ? null : (f.scope_id ? Number(f.scope_id) : null),
    severities: f.severities.length ? f.severities : null,
    sources: f.sources.length ? f.sources : null,
    metric_names: f.metric_names.split(',').map((s) => s.trim()).filter(Boolean),
    message_regex: f.message_regex.trim() || null,
    starts_at: asIst(f.starts_at), ends_at: asIst(f.ends_at),
    action: f.action, comment: f.comment.trim() || null,
  }
}

function ScopePicker({ form, set, groups, devices }) {
  const branches = useMemo(() => groups.flatMap((g) => (g.branches || []).map((b) => ({ ...b, group: g.name }))), [groups])
  return (
    <div className="grid grid-cols-2 gap-3">
      <SelectField label="Applies to" value={form.scope_type}
                   onChange={(e) => { set('scope_type', e.target.value); set('scope_id', null) }}>
        <option value="all">Every device</option>
        <option value="group">A group</option>
        <option value="branch">A branch</option>
        <option value="device">One device</option>
      </SelectField>
      {form.scope_type !== 'all' && (
        <SelectField label={form.scope_type === 'group' ? 'Group' : form.scope_type === 'branch' ? 'Branch' : 'Device'}
                     required value={form.scope_id ?? ''} onChange={(e) => set('scope_id', e.target.value || null)}>
          <option value="">Choose…</option>
          {form.scope_type === 'group' && groups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
          {form.scope_type === 'branch' && branches.map((b) => <option key={b.id} value={b.id}>{b.group} › {b.name}</option>)}
          {form.scope_type === 'device' && devices.map((d) => <option key={d.id} value={d.id}>{deviceName(d)} ({d.ip_address})</option>)}
        </SelectField>
      )}
    </div>
  )
}

function RuleEditor({ rule, groups, devices, onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(() => (rule ? ruleToForm(rule) : BLANK_RULE))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [test, setTest] = useState(null)
  const [testing, setTesting] = useState(false)
  const [days, setDays] = useState(7)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))

  const runTest = async () => {
    setError('')
    setTesting(true)
    try {
      const body = { ...formToBody(form), name: form.name.trim() || 'test', days }
      const r = await api.post('/alerts/suppression-rules/test', body)
      setTest(r.data)
    } catch (err) {
      setTest(null)
      setError(friendlyError(err, 'The rule could not be tested.'))
    } finally {
      setTesting(false)
    }
  }

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the rule a name.')
    if (form.scope_type !== 'all' && !form.scope_id) return setError(`Choose the ${form.scope_type} this rule applies to.`)
    setBusy(true)
    try {
      const body = formToBody(form)
      if (rule) await api.put(`/alerts/suppression-rules/${rule.id}`, body)
      else await api.post('/alerts/suppression-rules', body)
      toast.success(rule ? 'Suppression rule saved' : 'Suppression rule created', 'It applies to new alarms from now on.')
      onSaved()
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The rule could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open onClose={onClose} size="lg" icon={BellOff}
      title={rule ? `Edit “${rule.name}”` : 'New suppression rule'}
      description="Alarms that match every condition you set are held back (or dropped). Empty conditions match anything."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon={Save} onClick={save} loading={busy}>{rule ? 'Save rule' : 'Create rule'}</Button>
        </>
      }
    >
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-3 gap-3">
          <TextField className="col-span-2" label="Name" required value={form.name} maxLength={100}
                     onChange={(e) => set('name', e.target.value)} placeholder="e.g. Lab switches — ignore link flaps" />
          <SelectField label="Action" value={form.action} onChange={(e) => set('action', e.target.value)}
                       help={form.action === 'drop' ? 'Not stored at all; only counted.' : 'Kept, shown under Suppressed.'}>
            <option value="suppress">Suppress</option>
            <option value="drop">Drop</option>
          </SelectField>
        </div>

        <ScopePicker form={form} set={set} groups={groups} devices={devices} />

        <div>
          <span className="ui-label">Severities</span>
          <div className="flex flex-wrap gap-3">
            {SEVERITY_ORDER.map((s) => (
              <Checkbox key={s} label={SEVERITY_META[s].label} checked={form.severities.includes(s)}
                        onChange={() => set('severities', toggleIn(form.severities, s))} />
            ))}
          </div>
        </div>
        <div>
          <span className="ui-label">Sources</span>
          <div className="flex flex-wrap gap-3">
            {SOURCE_OPTIONS.map((s) => (
              <Checkbox key={s.key} label={s.label} checked={form.sources.includes(s.key)}
                        onChange={() => set('sources', toggleIn(form.sources, s.key))} />
            ))}
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <TextField label="Metrics" value={form.metric_names} onChange={(e) => set('metric_names', e.target.value)}
                     placeholder="if_oper_status, cpu_utilization" help="Comma-separated; empty matches all." />
          <TextField label="Message pattern" value={form.message_regex} maxLength={200}
                     onChange={(e) => set('message_regex', e.target.value)}
                     placeholder="(?i)link (up|down)" help="RE2 regular expression, searched anywhere in the message." />
        </div>

        <div className="grid grid-cols-2 gap-3">
          <TextField label="From (IST)" type="datetime-local" value={form.starts_at}
                     onChange={(e) => set('starts_at', e.target.value)} help="Empty: in force now." />
          <TextField label="Until (IST)" type="datetime-local" value={form.ends_at}
                     onChange={(e) => set('ends_at', e.target.value)} help="Empty: no end." />
        </div>

        <TextField label="Comment" value={form.comment} onChange={(e) => set('comment', e.target.value)}
                   placeholder="Why this rule exists, and who asked for it" />

        <div className="flex items-center gap-3">
          <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />
        </div>

        <Card className="p-4">
          <div className="flex items-center gap-2 flex-wrap">
            <FlaskConical size={14} aria-hidden="true" />
            <span className="text-[13px] font-medium">Test against history</span>
            <select className="ui-select" style={{ width: 120 }} value={days} aria-label="Look back"
                    onChange={(e) => setDays(Number(e.target.value))}>
              {[1, 7, 14, 31].map((d) => <option key={d} value={d}>Last {d} day{d === 1 ? '' : 's'}</option>)}
            </select>
            <Button size="sm" onClick={runTest} loading={testing}>Run test</Button>
          </div>
          {test && (
            <div className="mt-3 text-[12.5px] space-y-2">
              <p>
                Would have matched <strong>{test.matched}</strong> of {test.total.toLocaleString()} alarms
                ({test.occurrences.toLocaleString()} occurrences) on {test.devices} device{test.devices === 1 ? '' : 's'}
                {' '}in the last {test.days} day{test.days === 1 ? '' : 's'}.
              </p>
              {Object.keys(test.by_severity || {}).length > 0 && (
                <div className="flex gap-2 flex-wrap">
                  {Object.entries(test.by_severity).map(([s, n]) => (
                    <span key={s} className="inline-flex items-center gap-1"><SeverityBadge severity={s} /> {n}</span>
                  ))}
                </div>
              )}
              {test.sample?.length > 0 && (
                <ul className="space-y-1">
                  {test.sample.map((a) => (
                    <li key={a.id} className="flex gap-2 items-center">
                      <SeverityBadge severity={a.severity} />
                      <span className="ui-meta shrink-0">{a.device_label || '—'}</span>
                      <span className="truncate" title={a.message}>{a.message}</span>
                      <span className="ui-meta ui-num shrink-0 ml-auto">{fmtIst(a.triggered_at)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </Card>
      </div>
    </Modal>
  )
}

function describeRule(r) {
  const parts = []
  if (r.severities?.length) parts.push(r.severities.map((s) => SEVERITY_META[s]?.label || s).join('/'))
  if (r.sources?.length) parts.push(r.sources.map((s) => SOURCE_LABEL[s] || s).join('/'))
  if (r.metric_names?.length) parts.push(r.metric_names.join(', '))
  if (r.message_regex) parts.push(`/${r.message_regex}/`)
  return parts.length ? parts.join(' · ') : 'Every alarm'
}

function SuppressionRules({ groups, devices }) {
  const toast = useToast()
  const [rules, setRules] = useState(null)
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)  // null | 'new' | rule
  const [confirm, setConfirm] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    api.get('/alerts/suppression-rules')
      .then((r) => { setRules(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [])
  useEffect(() => { load() }, [load])

  const toggle = async (r) => {
    try {
      const { id, created_by, created_at, updated_at, scope_label, in_force, dropped, ...body } = r
      void id; void created_by; void created_at; void updated_at; void scope_label; void in_force; void dropped
      await api.put(`/alerts/suppression-rules/${r.id}`, { ...body, enabled: !r.enabled })
      load()
    } catch (err) {
      toast.error('Unable to change the rule', friendlyError(err))
    }
  }

  const remove = async () => {
    setBusy(true)
    try {
      await api.delete(`/alerts/suppression-rules/${confirm.id}`)
      toast.success('Suppression rule deleted', 'Alarms it was holding stay as they are; new ones are no longer matched.')
      setConfirm(null)
      load()
    } catch (err) {
      toast.error('Unable to delete the rule', friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card className="p-5 mb-5">
      <CardHeader
        title="Suppression rules"
        action={<Button size="sm" variant="primary" icon={Plus} onClick={() => setEditing('new')}>New rule</Button>}
      />
      <p className="ui-meta mt-1 mb-3">
        Maintenance windows and known noise. A suppressed alarm is kept with the rule’s name as its reason; a dropped one is only counted.
      </p>
      <TableContainer>
        {error ? <ErrorState description={error} onRetry={load} /> : !rules ? <TableSkeleton rows={3} columns={5} /> : (
          <table className="ui-table">
            <thead>
              <tr>
                <th scope="col">Rule</th>
                <th scope="col">Applies to</th>
                <th scope="col">Matches</th>
                <th scope="col" style={{ width: 210 }}>When (IST)</th>
                <th scope="col" style={{ width: 90 }}>Action</th>
                <th scope="col" style={{ width: 70 }}>On</th>
                <th className="ui-cell-actions" scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              {rules.length === 0 ? (
                <tr><td colSpan={7} style={{ height: 'auto' }}>
                  <EmptyState icon={BellOff} title="No suppression rules"
                              description="Add one for a maintenance window, or for noise you have decided to ignore." />
                </td></tr>
              ) : rules.map((r) => (
                <tr key={r.id} style={{ opacity: r.enabled ? 1 : 0.6 }}>
                  <td className="ui-cell-primary">
                    {r.name}
                    {r.comment && <span className="ui-meta block truncate" title={r.comment}>{r.comment}</span>}
                  </td>
                  <td>{r.scope_type === 'all' ? 'Every device' : (r.scope_label || `${r.scope_type} #${r.scope_id}`)}</td>
                  <td className="text-[12px]" style={{ maxWidth: 260 }}>
                    <span className="block truncate" title={describeRule(r)}>{describeRule(r)}</span>
                  </td>
                  <td className="text-[12px] ui-num">
                    {!r.starts_at && !r.ends_at ? 'Always' : (
                      <>
                        {r.starts_at ? fmtIst(r.starts_at) : 'now'} → {r.ends_at ? fmtIst(r.ends_at) : 'no end'}
                      </>
                    )}
                    {r.enabled && !r.in_force && <span className="block"><Tag>Not in force now</Tag></span>}
                  </td>
                  <td>
                    {r.action === 'drop'
                      ? <Tag tone="warning" title={`${r.dropped} dropped so far`}>Drop · {r.dropped}</Tag>
                      : <Tag>Suppress</Tag>}
                  </td>
                  <td><Switch checked={r.enabled} onChange={() => toggle(r)} label={r.enabled ? "On" : "Off"} /></td>
                  <td className="ui-cell-actions">
                    <span className="ui-row-action inline-flex">
                      <ActionMenu label="Rule actions" items={[
                        { label: 'Edit', icon: Pencil, onSelect: () => setEditing(r) },
                        { label: 'Delete', icon: Trash2, danger: true, onSelect: () => setConfirm(r) },
                      ]} />
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <TableFooter left={rules ? `${rules.length} rule${rules.length === 1 ? '' : 's'}` : 'Loading…'} />
      </TableContainer>

      {editing && (
        <RuleEditor rule={editing === 'new' ? null : editing} groups={groups} devices={devices}
                    onClose={() => setEditing(null)} onSaved={load} />
      )}
      <ConfirmDialog
        open={Boolean(confirm)} onClose={() => setConfirm(null)} onConfirm={remove} loading={busy} icon={Trash2}
        title="Delete suppression rule" confirmLabel="Delete rule"
        message={confirm ? `“${confirm.name}” will stop matching new alarms.` : ''}
      />
    </Card>
  )
}

function NumberField({ label, value, onChange, min, max, help, suffix = 's' }) {
  return (
    <TextField
      label={suffix ? `${label} (${suffix})` : label} type="number" min={min} max={max} value={value ?? ''} help={help}
      onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))}
    />
  )
}

export function PipelineSettings() {
  const toast = useToast()
  const [form, setForm] = useState(null)
  const [noHold, setNoHold] = useState([])
  const [error, setError] = useState(null)
  const [saveError, setSaveError] = useState('')
  const [busy, setBusy] = useState(false)
  const [savedAt, setSavedAt] = useState(null)

  const load = useCallback(() => {
    api.get('/alerts/settings')
      .then((r) => {
        const { updated_at, updated_by, no_hold_sources, ...rest } = r.data
        void updated_by
        setForm(rest)
        setNoHold(no_hold_sources || [])
        setSavedAt(updated_at)
        setError(null)
      })
      .catch((e) => setError(friendlyError(e)))
  }, [])
  useEffect(() => { load() }, [load])

  if (error) return <ErrorState title="Unable to load alarm settings" description={error} onRetry={load} />
  if (!form) return <PanelSkeleton />

  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const holdSources = SOURCE_OPTIONS.filter((s) => !noHold.includes(s.key))
  const setOverride = (src, k, v) => setForm((f) => {
    const cur = { ...(f.hold_overrides?.[src] || {}) }
    if (v === '' || v === null) delete cur[k]
    else cur[k] = v
    const next = { ...(f.hold_overrides || {}) }
    if (cur.raise === undefined && cur.clear === undefined) delete next[src]
    else next[src] = { raise: cur.raise ?? f.hold_raise_seconds_default, clear: cur.clear ?? f.hold_clear_seconds_default }
    return { ...f, hold_overrides: next }
  })

  const save = async () => {
    setSaveError('')
    const empty = Object.entries(form).find(([k, v]) => k !== 'hold_overrides' && v === '')
    if (empty) return setSaveError('Fill in every number before saving.')
    setBusy(true)
    try {
      const r = await api.put('/alerts/settings', form)
      setSavedAt(r.data.updated_at)
      toast.success('Alarm settings saved', 'The poller and receivers pick them up within a minute.')
    } catch (err) {
      setSaveError(friendlyError(err, 'The settings could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      {saveError && <Callout tone="danger" className="mb-3">{saveError}</Callout>}
      <div className="grid gap-5" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(340px, 1fr))' }}>
        <Card className="p-5">
          <CardHeader title={<span className="inline-flex items-center gap-2"><Timer size={14} /> Raise and clear holds</span>} />
          <p className="ui-meta mt-1 mb-3">
            A condition must hold this long before an alarm is raised, and be gone this long before it clears. Stops one bad poll from paging anyone.
          </p>
          <div className="grid grid-cols-2 gap-3">
            <NumberField label="Raise after" min={0} max={3600} value={form.hold_raise_seconds_default}
                         onChange={(v) => set('hold_raise_seconds_default', v)} />
            <NumberField label="Clear after" min={0} max={3600} value={form.hold_clear_seconds_default}
                         onChange={(v) => set('hold_clear_seconds_default', v)} />
          </div>
          <table className="ui-table mt-4">
            <thead><tr><th scope="col">Source</th><th scope="col">Raise (s)</th><th scope="col">Clear (s)</th></tr></thead>
            <tbody>
              {holdSources.map((s) => {
                const o = form.hold_overrides?.[s.key]
                return (
                  <tr key={s.key}>
                    <td>{s.label}</td>
                    {['raise', 'clear'].map((k) => (
                      <td key={k}>
                        <input className="ui-input" type="number" min={0} max={3600} style={{ width: 90 }}
                               aria-label={`${s.label} ${k} hold`}
                               placeholder={String(k === 'raise' ? form.hold_raise_seconds_default : form.hold_clear_seconds_default)}
                               value={o?.[k] ?? ''}
                               onChange={(e) => setOverride(s.key, k, e.target.value === '' ? '' : Number(e.target.value))} />
                      </td>
                    ))}
                  </tr>
                )
              })}
            </tbody>
          </table>
          {noHold.length > 0 && (
            <p className="ui-meta mt-2">
              {noHold.map((s) => SOURCE_LABEL[s] || s).join(', ')} are one-off events and are never held.
            </p>
          )}
        </Card>

        <Card className="p-5">
          <CardHeader title={<span className="inline-flex items-center gap-2"><Waves size={14} /> Flood control</span>} />
          <p className="ui-meta mt-1 mb-3">
            Past these rates new alarms are held back and one summary alarm is raised instead. It clears after the quiet period.
          </p>
          <div className="grid grid-cols-2 gap-3">
            <NumberField label="Per device, max alarms" suffix="" min={1} max={10000} value={form.flood_device_limit}
                         onChange={(v) => set('flood_device_limit', v)} />
            <NumberField label="Per device, window" min={5} max={3600} value={form.flood_device_window_s}
                         onChange={(v) => set('flood_device_window_s', v)} />
            <NumberField label="Whole estate, max alarms" suffix="" min={1} max={100000} value={form.flood_global_limit}
                         onChange={(v) => set('flood_global_limit', v)} />
            <NumberField label="Whole estate, window" min={5} max={3600} value={form.flood_global_window_s}
                         onChange={(v) => set('flood_global_window_s', v)} />
            <NumberField label="Quiet before ending" min={10} max={3600} value={form.flood_quiet_s}
                         onChange={(v) => set('flood_quiet_s', v)} />
          </div>
        </Card>

        <Card className="p-5">
          <CardHeader title="Parent correlation" />
          <p className="ui-meta mt-1 mb-3">
            When a device’s upstream parent is down, the device’s alarms are folded under the parent’s instead of paging separately.
            Set parents on each device, or use Topology › Suggest parents.
          </p>
          <div className="space-y-3">
            <Switch checked={form.correlation_enabled} onChange={(v) => set('correlation_enabled', v)} label="Fold alarms under a down parent" />
            <NumberField label="Grace after the parent recovers" min={0} max={3600} value={form.correlation_grace_s}
                         onChange={(v) => set('correlation_grace_s', v)}
                         help="Children that stay down this long after the parent is back are raised on their own." />
          </div>
        </Card>
      </div>
      <div className="flex items-center gap-3 mt-4">
        <Button variant="primary" icon={Save} onClick={save} loading={busy}>Save settings</Button>
        {savedAt && <span className="ui-meta">Last saved {fmtIst(savedAt)}</span>}
      </div>
    </>
  )
}

/** Suppression rules, with the groups and devices their scope picker needs.
    Shown on the Maintenance & suppression page (administrators). */
export function SuppressionRulesSection() {
  const [groups, setGroups] = useState([])
  const [devices, setDevices] = useState([])
  useEffect(() => {
    api.get('/subnet-groups').then((r) => setGroups(r.data || [])).catch(() => {})
    api.get('/devices').then((r) => setDevices(r.data || [])).catch(() => {})
  }, [])
  return <SuppressionRules groups={groups} devices={devices} />
}

/* Formerly the Alerts page's Settings tab. Its two halves now live where they
   belong: suppression rules beside maintenance windows (both hold alarms
   back), and the raise/clear, flood and correlation settings in Alarm
   workflow → General. Kept as one component for anything still importing it. */
export default function AlarmSettings() {
  return (
    <>
      <SuppressionRulesSection />
      <PipelineSettings />
    </>
  )
}

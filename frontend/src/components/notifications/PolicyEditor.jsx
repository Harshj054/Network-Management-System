import { useState } from 'react'
import { BellRing, Plus, Save, X } from 'lucide-react'
import api from '../../api'
import {
  Button, Callout, IconButton, Modal, Switch, TextField, friendlyError, useToast,
} from '../ui'
import { ChipSelect, ScopeFields } from '../rules/shared'
import { ALARM_SOURCES, CATEGORIES, SEVERITIES, scopeIdOut, useScopeOptions } from '../rules/constants'

/* Create or edit a notification policy (Task 5.1): which alarms, when (IST
   days and hours), to whom, through which channels, escalating how. */

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

function IdChips({ label, options, value, onChange, help }) {
  return (
    <div>
      {label && <span className="ui-label">{label}</span>}
      <div className="flex flex-wrap gap-1">
        {options.map((o) => {
          const on = value.includes(o.id)
          return (
            <button key={o.id} type="button" aria-pressed={on} className="ui-badge"
                    onClick={() => onChange(on ? value.filter((x) => x !== o.id) : [...value, o.id])}
                    style={{ cursor: 'pointer', border: `1px solid ${on ? 'var(--accent)' : 'var(--border)'}`,
                             background: on ? 'var(--accent-dim)' : 'transparent',
                             color: on ? 'var(--accent-text)' : 'var(--text-secondary)' }}>
              {o.label}
            </button>
          )
        })}
        {!options.length && <span className="ui-meta">none available</span>}
      </div>
      {help && <p className="ui-help m-0 mt-1">{help}</p>}
    </div>
  )
}

function Windows({ value, onChange }) {
  const set = (i, k, v) => onChange(value.map((w, j) => (j === i ? { ...w, [k]: v } : w)))
  return (
    <div>
      <span className="ui-label">When (IST)</span>
      {value.length === 0 && <p className="ui-meta m-0">Always — every day, all day.</p>}
      <div className="space-y-2">
        {value.map((w, i) => (
          <div key={i} className="flex flex-wrap items-center gap-2">
            <div className="flex gap-1">
              {DAYS.map((d, n) => {
                const on = w.days.includes(n)
                return (
                  <button key={d} type="button" aria-pressed={on} className="ui-badge"
                          onClick={() => set(i, 'days', on ? w.days.filter((x) => x !== n) : [...w.days, n].sort())}
                          style={{ cursor: 'pointer', border: `1px solid ${on ? 'var(--accent)' : 'var(--border)'}`,
                                   background: on ? 'var(--accent-dim)' : 'transparent',
                                   color: on ? 'var(--accent-text)' : 'var(--text-secondary)' }}>{d}</button>
                )
              })}
            </div>
            <input className="ui-input font-mono" style={{ width: 80 }} value={w.start} aria-label="From (HH:MM)"
                   onChange={(e) => set(i, 'start', e.target.value)} placeholder="08:00" />
            <span className="ui-meta">to</span>
            <input className="ui-input font-mono" style={{ width: 80 }} value={w.end} aria-label="Until (HH:MM)"
                   onChange={(e) => set(i, 'end', e.target.value)} placeholder="20:00" />
            <IconButton icon={X} label="Remove window" onClick={() => onChange(value.filter((_, j) => j !== i))} />
          </div>
        ))}
      </div>
      <Button size="sm" className="mt-1.5" icon={Plus}
              onClick={() => onChange([...value, { days: [0, 1, 2, 3, 4], start: '09:00', end: '18:00' }])}>Add time window</Button>
      <p className="ui-help m-0 mt-1">24-hour HH:MM; “24:00” is end of day. A window ending before it starts runs past midnight.</p>
    </div>
  )
}

export default function PolicyEditor({ policy, registry, channels, users, teams, onClose, onSaved }) {
  const toast = useToast()
  const opts = useScopeOptions(false)
  const [form, setForm] = useState(() => ({
    name: policy?.name || '', description: policy?.description || '', enabled: policy?.enabled ?? true,
    priority: policy?.priority ?? 100, stop_on_match: policy?.stop_on_match ?? false,
    scope_type: policy?.scope_type || 'all', scope_id: policy?.scope_id ?? '',
    severities: policy?.severities || [], sources: policy?.sources || [], categories: policy?.categories || [],
    on_events: policy?.on_events || ['raised'], schedule: policy?.schedule || [],
    user_ids: policy?.user_ids || [], team_ids: policy?.team_ids || [], notify_assignee: policy?.notify_assignee ?? false,
    steps: (policy?.steps || [{ delay_minutes: 0, channel_ids: [], user_ids: [], team_ids: [], until: 'acknowledged' }])
      .map((s) => ({ delay_minutes: 0, user_ids: [], team_ids: [], until: 'acknowledged', ...s })),
    throttle_minutes: policy?.throttle_minutes ?? 0, max_per_hour: policy?.max_per_hour ?? '',
  }))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const setStep = (i, k, v) => set('steps', form.steps.map((s, j) => (j === i ? { ...s, [k]: v } : s)))

  const chanOpts = channels.map((c) => ({ id: c.id, label: `${c.name} (${c.kind})${c.enabled ? '' : ' — off'}` }))
  const userOpts = users.filter((u) => u.is_active !== false).map((u) => ({ id: u.id, label: u.username }))
  const teamOpts = teams.map((t) => ({ id: t.id, label: t.name }))

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the policy a name.')
    if (form.steps.some((s) => !s.channel_ids.length)) return setError('Every step needs at least one channel.')
    const body = {
      name: form.name.trim(), description: form.description.trim() || null, enabled: form.enabled,
      priority: Number(form.priority), stop_on_match: form.stop_on_match,
      scope_type: form.scope_type, scope_id: scopeIdOut(form.scope_type, form.scope_id),
      severities: form.severities.length ? form.severities : null, sources: form.sources.length ? form.sources : null,
      categories: form.categories.length ? form.categories : null, on_events: form.on_events,
      schedule: form.schedule, user_ids: form.user_ids, team_ids: form.team_ids, notify_assignee: form.notify_assignee,
      steps: form.steps.map((s, i) => ({ ...s, delay_minutes: i === 0 ? 0 : Number(s.delay_minutes) })),
      throttle_minutes: Number(form.throttle_minutes) || 0,
      max_per_hour: form.max_per_hour === '' ? null : Number(form.max_per_hour),
    }
    setBusy(true)
    try {
      if (policy) await api.put(`/notifications/policies/${policy.id}`, body)
      else await api.post('/notifications/policies', body)
      toast.success('Policy saved'); onSaved?.(); onClose()
    } catch (err) { setError(friendlyError(err)) } finally { setBusy(false) }
  }

  return (
    <Modal open onClose={onClose} size="lg" icon={BellRing} title={policy ? `Edit “${policy.name}”` : 'New notification policy'}
           description="Policies are tried by priority (lowest first); every match notifies unless an earlier one stops the search."
           footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
             <Button variant="primary" icon={Save} loading={busy} onClick={save}>Save</Button></>}>
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-3 gap-3">
          <TextField label="Name" required value={form.name} onChange={(e) => set('name', e.target.value)} className="col-span-2" />
          <TextField label="Priority" type="number" min={0} value={form.priority} onChange={(e) => set('priority', e.target.value)} />
        </div>
        <TextField label="Description" value={form.description} onChange={(e) => set('description', e.target.value)} />

        <ScopeFields type={form.scope_type} id={form.scope_id} opts={opts} types={['all', 'critical', 'group', 'branch', 'device']}
                     onChange={(t, id) => setForm((f) => ({ ...f, scope_type: t, scope_id: id }))} />
        <ChipSelect label="Severities (none = any)" options={SEVERITIES} value={form.severities} onChange={(v) => set('severities', v)} />
        <ChipSelect label="Sources (none = any)" options={ALARM_SOURCES} value={form.sources} onChange={(v) => set('sources', v)} />
        <ChipSelect label="Categories (none = any)" options={CATEGORIES} value={form.categories} onChange={(v) => set('categories', v)} />
        <ChipSelect label="Notify on" options={registry?.events || ['raised']} value={form.on_events} onChange={(v) => set('on_events', v)}
                    help="Escalation steps apply to “raised”; other events use the first step’s channels." />

        <Windows value={form.schedule} onChange={(v) => set('schedule', v)} />

        <div className="space-y-2">
          <span className="ui-label">Recipients (for pop-ups and audio; named in scripts, traps and webhooks)</span>
          <IdChips label="People" options={userOpts} value={form.user_ids} onChange={(v) => set('user_ids', v)} />
          <IdChips label="Teams" options={teamOpts} value={form.team_ids} onChange={(v) => set('team_ids', v)} />
          <Switch checked={form.notify_assignee} onChange={(v) => set('notify_assignee', v)} label="Also the alarm’s assigned person or team" />
          <p className="ui-help m-0">People who cannot see the alarm’s device are left out.</p>
        </div>

        <div>
          <span className="ui-label">Steps</span>
          <div className="space-y-2">
            {form.steps.map((s, i) => (
              <div key={i} className="p-3 space-y-2" style={{ border: '1px solid var(--border-subtle)', borderRadius: 8 }}>
                <div className="flex items-center gap-2">
                  <strong className="text-[12.5px]">{i === 0 ? 'Step 1 — immediately' : `Escalation ${i}`}</strong>
                  {i > 0 && (
                    <>
                      <span className="ui-meta">after</span>
                      <input className="ui-input ui-num" type="number" min={1} style={{ width: 80 }} value={s.delay_minutes}
                             aria-label="Delay in minutes" onChange={(e) => setStep(i, 'delay_minutes', e.target.value)} />
                      <span className="ui-meta">min, while not</span>
                      <select className="ui-select" style={{ width: 140 }} value={s.until} aria-label="Stop when"
                              onChange={(e) => setStep(i, 'until', e.target.value)}>
                        <option value="acknowledged">acknowledged</option>
                        <option value="cleared">cleared</option>
                      </select>
                      <IconButton className="ml-auto" icon={X} label="Remove step" onClick={() => set('steps', form.steps.filter((_, j) => j !== i))} />
                    </>
                  )}
                </div>
                <IdChips label="Channels" options={chanOpts} value={s.channel_ids} onChange={(v) => setStep(i, 'channel_ids', v)} />
                {i > 0 && (
                  <>
                    <IdChips label="Escalate to people (none = the policy’s recipients)" options={userOpts} value={s.user_ids || []} onChange={(v) => setStep(i, 'user_ids', v)} />
                    <IdChips label="Escalate to teams" options={teamOpts} value={s.team_ids || []} onChange={(v) => setStep(i, 'team_ids', v)} />
                  </>
                )}
              </div>
            ))}
          </div>
          <Button size="sm" className="mt-1.5" icon={Plus} disabled={form.steps.length >= 10}
                  onClick={() => {
                    const last = Number(form.steps[form.steps.length - 1].delay_minutes) || 0
                    set('steps', [...form.steps, { delay_minutes: last + 15, channel_ids: [], user_ids: [], team_ids: [], until: 'acknowledged' }])
                  }}>Add escalation step</Button>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <TextField label="Throttle (minutes)" type="number" min={0} value={form.throttle_minutes}
                     onChange={(e) => set('throttle_minutes', e.target.value)}
                     help="At most one new-alarm notice per device in this period. 0 = off." />
          <TextField label="Max alarms per hour" type="number" min={1} value={form.max_per_hour}
                     onChange={(e) => set('max_per_hour', e.target.value)} help="Cap for the whole policy (clears excepted). Empty = no cap." />
        </div>
        <div className="flex gap-6">
          <Switch checked={form.stop_on_match} onChange={(v) => set('stop_on_match', v)} label="Stop at this policy when it matches" />
          <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />
        </div>
      </div>
    </Modal>
  )
}

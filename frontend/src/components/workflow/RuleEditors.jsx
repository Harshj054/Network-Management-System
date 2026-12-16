import { useState } from 'react'
import { Plus, Save, Users, Workflow, X } from 'lucide-react'
import api from '../../api'
import { Button, Callout, IconButton, Modal, SelectField, Switch, TextField, friendlyError, useToast } from '../ui'
import { ChipSelect, ScopeFields } from '../rules/shared'
import { ALARM_SOURCES, CATEGORIES, IMPACTS, SEVERITIES, scopeIdOut, useScopeOptions } from '../rules/constants'

/* Editors for the alarm workflow settings (Task 4.4). */

export function TeamEditor({ team, users, onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(() => ({
    name: team?.name || '', description: team?.description || '', enabled: team?.enabled ?? true,
    members: (team?.members || []).map((m) => ({ user_id: m.user_id, role: m.role })),
  }))
  const [pick, setPick] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const name = (id) => users.find((u) => u.id === id)?.username || `#${id}`
  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the team a name.')
    setBusy(true)
    try {
      const body = { ...form, name: form.name.trim(), description: form.description.trim() || null }
      if (team) await api.put(`/teams/${team.id}`, body)
      else await api.post('/teams', body)
      toast.success(team ? 'Team saved' : 'Team created'); onSaved?.(); onClose()
    } catch (err) { setError(friendlyError(err)) } finally { setBusy(false) }
  }
  return (
    <Modal open onClose={onClose} icon={Users} title={team ? `Edit “${team.name}”` : 'New team'}
           footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
             <Button variant="primary" icon={Save} loading={busy} onClick={save}>{team ? 'Save' : 'Create'}</Button></>}>
      <div className="space-y-3">
        {error && <Callout tone="danger">{error}</Callout>}
        <TextField label="Name" required value={form.name} onChange={(e) => set('name', e.target.value)} />
        <TextField label="Description" value={form.description} onChange={(e) => set('description', e.target.value)} />
        <div>
          <span className="ui-label">Members</span>
          {form.members.length === 0 && <p className="ui-meta m-0">Nobody yet.</p>}
          <div className="space-y-1.5">
            {form.members.map((m, i) => (
              <div key={m.user_id} className="flex items-center gap-2">
                <span className="flex-1 text-[12.5px]">{name(m.user_id)}</span>
                <select className="ui-select" style={{ width: 110 }} value={m.role} aria-label="Role"
                        onChange={(e) => set('members', form.members.map((x, j) => (j === i ? { ...x, role: e.target.value } : x)))}>
                  <option value="member">Member</option>
                  <option value="lead">Lead</option>
                </select>
                <IconButton icon={X} label="Remove" onClick={() => set('members', form.members.filter((_, j) => j !== i))} />
              </div>
            ))}
          </div>
          <div className="flex gap-2 mt-2">
            <select className="ui-select flex-1" value={pick} aria-label="Add a person" onChange={(e) => setPick(e.target.value)}>
              <option value="">Add a person…</option>
              {users.filter((u) => u.is_active !== false && !form.members.some((m) => m.user_id === u.id))
                .map((u) => <option key={u.id} value={u.id}>{u.username} ({u.role})</option>)}
            </select>
            <Button icon={Plus} disabled={!pick}
                    onClick={() => { set('members', [...form.members, { user_id: Number(pick), role: 'member' }]); setPick('') }}>Add</Button>
          </div>
        </div>
        <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />
      </div>
    </Modal>
  )
}

/** Assignment rule (kind = 'assignment') or stakeholder rule (kind = 'stakeholder'). */
export function ScopedRuleEditor({ kind, rule, teams, users, onClose, onSaved }) {
  const toast = useToast()
  const opts = useScopeOptions(false)
  const assignment = kind === 'assignment'
  const [form, setForm] = useState(() => ({
    name: rule?.name || '', enabled: rule?.enabled ?? true, priority: rule?.priority ?? 100,
    scope_type: rule?.scope_type || 'all', scope_id: rule?.scope_id ?? '',
    severities: rule?.severities || [], sources: rule?.sources || [], categories: rule?.categories || [],
    team_id: rule?.team_id ?? '', user_id: rule?.user_id ?? '', set_impact: rule?.set_impact || '',
    on_events: rule?.on_events || ['raised'],
  }))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the rule a name.')
    if (!form.team_id && !form.user_id) return setError('Choose a team or a person.')
    const body = {
      name: form.name.trim(), enabled: form.enabled, scope_type: form.scope_type,
      scope_id: scopeIdOut(form.scope_type, form.scope_id),
      severities: form.severities.length ? form.severities : null, sources: form.sources.length ? form.sources : null,
      team_id: form.team_id ? Number(form.team_id) : null, user_id: form.user_id ? Number(form.user_id) : null,
      ...(assignment
        ? { priority: Number(form.priority), categories: form.categories.length ? form.categories : null, set_impact: form.set_impact || null }
        : { on_events: form.on_events }),
    }
    const base = assignment ? '/workflow/assignment-rules' : '/workflow/stakeholder-rules'
    setBusy(true)
    try {
      if (rule) await api.put(`${base}/${rule.id}`, body)
      else await api.post(base, body)
      toast.success('Rule saved'); onSaved?.(); onClose()
    } catch (err) { setError(friendlyError(err)) } finally { setBusy(false) }
  }
  return (
    <Modal open onClose={onClose} size="lg" icon={Workflow}
           title={`${rule ? 'Edit' : 'New'} ${assignment ? 'assignment' : 'stakeholder'} rule`}
           description={assignment
             ? 'The first enabled rule (lowest priority number) that matches a new alarm assigns it.'
             : 'Records who should be told about matching alarms. Nothing is emailed or texted — delivery comes in Phase 5.'}
           footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
             <Button variant="primary" icon={Save} loading={busy} onClick={save}>Save</Button></>}>
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-3 gap-3">
          <TextField label="Name" required value={form.name} onChange={(e) => set('name', e.target.value)} className="col-span-2" />
          {assignment && <TextField label="Priority" type="number" min={0} value={form.priority} onChange={(e) => set('priority', e.target.value)} />}
        </div>
        <ScopeFields type={form.scope_type} id={form.scope_id} opts={opts} types={['all', 'critical', 'group', 'branch', 'device']}
                     onChange={(t, id) => setForm((f) => ({ ...f, scope_type: t, scope_id: id }))} />
        <ChipSelect label="Severities (none = any)" options={SEVERITIES} value={form.severities} onChange={(v) => set('severities', v)} />
        <ChipSelect label="Sources (none = any)" options={ALARM_SOURCES} value={form.sources} onChange={(v) => set('sources', v)} />
        {assignment && <ChipSelect label="Event categories (none = any)" options={CATEGORIES} value={form.categories}
                                   onChange={(v) => set('categories', v)} help="Alarms without a category count as “other”." />}
        {!assignment && <ChipSelect label="Record on" options={['raised', 'assigned', 'overdue', 'resolved']}
                                    value={form.on_events} onChange={(v) => set('on_events', v)} />}
        <div className="grid grid-cols-3 gap-3">
          <SelectField label="Team" value={form.team_id} onChange={(e) => set('team_id', e.target.value)}>
            <option value="">—</option>
            {teams.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
          </SelectField>
          <SelectField label="Person" value={form.user_id} onChange={(e) => set('user_id', e.target.value)}>
            <option value="">—</option>
            {users.map((u) => <option key={u.id} value={u.id}>{u.username}</option>)}
          </SelectField>
          {assignment && (
            <SelectField label="Set impact" value={form.set_impact} onChange={(e) => set('set_impact', e.target.value)}
                         help="Else High for critical devices, Medium otherwise.">
              <option value="">Default</option>
              {IMPACTS.map((i) => <option key={i} value={i}>{i}</option>)}
            </SelectField>
          )}
        </div>
        <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />
      </div>
    </Modal>
  )
}

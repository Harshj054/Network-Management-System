import { useCallback, useEffect, useState } from 'react'
import { CalendarClock, Database, Globe, Plus, Server, ServerCog, Trash2, Pencil } from 'lucide-react'
import { Navigate, useSearchParams } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import Pollers from './Pollers'
import api from '../api'
import PollingPanel from '../components/polling/PollingPanel'
import RetentionPanel from '../components/polling/RetentionPanel'
import { ORG_TZ, fmtInterval, fmtIst } from '../components/polling/polling'
import {
  Button, Card, CardHeader, ConfirmDialog, EmptyState, ErrorState, IconButton, Modal,
  PageHeader, PanelSkeleton, SelectField, Tabs, Tag, TextField, friendlyError, useToast,
} from '../components/ui'

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']   // bit 0 = Monday
const TIMEZONES = [ORG_TZ, 'UTC', 'Asia/Dubai', 'Asia/Singapore', 'Europe/London',
  'Europe/Berlin', 'America/New_York', 'America/Los_Angeles', 'Australia/Sydney']
const INTERVALS = [10, 30, 60, 120, 300, 600, 900, 1800, 3600]

function daysLabel(mask) {
  if (mask === 127) return 'Every day'
  if (mask === 31) return 'Mon–Fri'
  if (mask === 96) return 'Sat–Sun'
  return DAYS.filter((_, i) => mask & (1 << i)).join(', ')
}

const hhmm = (t) => (t || '').slice(0, 5)

function IntervalSelect({ value, onChange, label }) {
  return (
    <SelectField label={label} value={value === null ? 'off' : String(value)}
                 onChange={(e) => onChange(e.target.value === 'off' ? null : Number(e.target.value))}>
      {INTERVALS.map((s) => <option key={s} value={s}>{fmtInterval(s)}</option>)}
      <option value="off">Do not poll</option>
    </SelectField>
  )
}

const BLANK = {
  name: '', description: '', timezone: ORG_TZ, default_interval_seconds: 900,
  windows: [{ name: 'Business hours', days: 31, start_local: '09:00', end_local: '18:00', interval_seconds: 60 }],
}

function ProfileEditor({ profile, onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(() => (profile ? {
    name: profile.name, description: profile.description || '', timezone: profile.timezone,
    default_interval_seconds: profile.default_interval_seconds,
    windows: profile.windows.map((w) => ({
      name: w.name, days: w.days, start_local: hhmm(w.start_local), end_local: hhmm(w.end_local),
      interval_seconds: w.interval_seconds,
    })),
  } : BLANK))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const setWin = (i, k, v) => setForm((f) => ({
    ...f, windows: f.windows.map((w, j) => (j === i ? { ...w, [k]: v } : w)),
  }))

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the profile a name.')
    if (form.windows.some((w) => !w.days)) return setError('Every window needs at least one day.')
    setBusy(true)
    try {
      if (profile) await api.put(`/polling/profiles/${profile.id}`, form)
      else await api.post('/polling/profiles', form)
      toast.success(profile ? 'Profile saved. The poller picks it up within seconds.' : 'Profile created.')
      onSaved()
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The profile could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open onClose={onClose} size="lg" icon={CalendarClock}
      title={profile ? `Edit “${profile.name}”` : 'New schedule profile'}
      description="Windows are checked top to bottom; the first that matches wins. Outside every window the default applies."
      footer={(
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={busy} onClick={save}>Save</Button>
        </>
      )}
    >
      <div className="space-y-3">
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <TextField label="Name" required value={form.name} maxLength={100}
                     onChange={(e) => set('name', e.target.value)} />
          <SelectField label="Timezone" value={form.timezone} onChange={(e) => set('timezone', e.target.value)}
                       help={form.timezone === ORG_TZ ? 'IST, the organisation timezone' : undefined}>
            {TIMEZONES.map((tz) => <option key={tz} value={tz}>{tz === ORG_TZ ? `${tz} (IST)` : tz}</option>)}
          </SelectField>
        </div>
        <TextField label="Description" value={form.description} maxLength={2000}
                   onChange={(e) => set('description', e.target.value)} />
        <div className="max-w-xs">
          <IntervalSelect label="Outside every window" value={form.default_interval_seconds}
                          onChange={(v) => set('default_interval_seconds', v)} />
        </div>

        <div>
          <p className="ui-label">Windows</p>
          <div className="space-y-2">
            {form.windows.map((w, i) => (
              <div key={i} className="p-3 rounded-lg" style={{ border: '1px solid var(--border)' }}>
                <div className="grid grid-cols-2 md:grid-cols-5 gap-2 items-end">
                  <TextField label="Name" value={w.name} maxLength={60}
                             onChange={(e) => setWin(i, 'name', e.target.value)} className="col-span-2 md:col-span-1" />
                  <TextField label="From" type="time" value={w.start_local}
                             onChange={(e) => setWin(i, 'start_local', e.target.value)} />
                  <TextField label="To" type="time" value={w.end_local}
                             onChange={(e) => setWin(i, 'end_local', e.target.value)} />
                  <IntervalSelect label="Every" value={w.interval_seconds}
                                  onChange={(v) => setWin(i, 'interval_seconds', v)} />
                  <div className="flex gap-1 justify-end">
                    <IconButton icon={Trash2} label="Remove window" danger
                                onClick={() => set('windows', form.windows.filter((_, j) => j !== i))} />
                  </div>
                </div>
                <div className="flex flex-wrap gap-1 mt-2">
                  {DAYS.map((d, bit) => {
                    const on = Boolean(w.days & (1 << bit))
                    return (
                      <button key={d} type="button" aria-pressed={on}
                              className={`ui-btn ui-btn-sm ${on ? 'ui-btn-primary' : 'ui-btn-secondary'}`}
                              onClick={() => setWin(i, 'days', w.days ^ (1 << bit))}>
                        {d}
                      </button>
                    )
                  })}
                  {w.end_local <= w.start_local && w.start_local && (
                    <span className="text-xs self-center ml-2" style={{ color: 'var(--text-muted)' }}>
                      Runs past midnight into the next day
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
          <Button size="sm" icon={Plus} className="mt-2" disabled={form.windows.length >= 50}
                  onClick={() => set('windows', [...form.windows, {
                    name: 'Window', days: 31, start_local: '09:00', end_local: '18:00', interval_seconds: 300,
                  }])}>
            Add window
          </Button>
        </div>
        {error && <p className="ui-error-text">{typeof error === 'string' ? error : 'Could not save.'}</p>}
      </div>
    </Modal>
  )
}

function Profiles({ canEdit }) {
  const toast = useToast()
  const [profiles, setProfiles] = useState(null)
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(undefined)   // undefined: closed, null: new
  const [deleting, setDeleting] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      setProfiles((await api.get('/polling/profiles')).data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'The profiles could not be loaded.'))
    }
  }, [])
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const remove = async () => {
    setBusy(true)
    try {
      await api.delete(`/polling/profiles/${deleting.id}`)
      toast.success('Profile deleted.')
      setDeleting(null)
      load()
    } catch (err) {
      const d = err.response?.data?.detail
      toast.error(d?.message
        ? `${d.message} ${d.used_by?.slice(0, 5).join('; ') || ''}`
        : friendlyError(err, 'The profile could not be deleted.'))
      setDeleting(null)
    } finally {
      setBusy(false)
    }
  }

  if (error) return <ErrorState description={error} onRetry={load} />
  if (!profiles) return <PanelSkeleton rows={4} />

  return (
    <Card className="p-4">
      <CardHeader title="Schedule profiles"
                  action={canEdit && <Button size="sm" variant="primary" icon={Plus} onClick={() => setEditing(null)}>New profile</Button>} />
      {profiles.length === 0 ? (
        <EmptyState icon={CalendarClock} title="No profiles yet"
                    description="A profile polls at different intervals by time of day and weekday, e.g. every minute in business hours and every 15 minutes at night." />
      ) : (
        <div className="overflow-x-auto mt-3">
          <table className="ui-table w-full">
            <thead>
              <tr><th>Profile</th><th>Windows</th><th>Otherwise</th><th>Right now</th><th>Used by</th><th aria-label="Actions" /></tr>
            </thead>
            <tbody>
              {profiles.map((p) => (
                <tr key={p.id}>
                  <td>
                    <strong>{p.name}</strong>
                    <span className="block text-xs" style={{ color: 'var(--text-muted)' }}>
                      {p.timezone === ORG_TZ ? 'IST' : p.timezone}{p.description ? ` · ${p.description}` : ''}
                    </span>
                  </td>
                  <td className="text-xs">
                    {p.windows.length === 0 ? '—' : p.windows.map((w) => (
                      <span key={w.id} className="block">
                        {w.name}: {daysLabel(w.days)} {hhmm(w.start_local)}–{hhmm(w.end_local)} · {fmtInterval(w.interval_seconds)}
                      </span>
                    ))}
                  </td>
                  <td className="ui-num">{fmtInterval(p.default_interval_seconds)}</td>
                  <td className="text-xs">
                    {fmtInterval(p.now_interval)}{p.now_window ? ` (${p.now_window})` : ''}
                    {p.next_change && <span className="block" style={{ color: 'var(--text-muted)' }}>until {fmtIst(p.next_change)}</span>}
                  </td>
                  <td>{p.used_by ? <Tag tone="accent">{p.used_by}</Tag> : <Tag>Unused</Tag>}</td>
                  <td className="text-right whitespace-nowrap">
                    {canEdit && <IconButton icon={Pencil} label={`Edit ${p.name}`} onClick={() => setEditing(p)} />}
                    {canEdit && <IconButton icon={Trash2} label={`Delete ${p.name}`} danger onClick={() => setDeleting(p)} />}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {editing !== undefined && (
        <ProfileEditor profile={editing} onClose={() => setEditing(undefined)} onSaved={load} />
      )}
      <ConfirmDialog
        open={Boolean(deleting)} onClose={() => setDeleting(null)} onConfirm={remove} loading={busy}
        title="Delete profile?" confirmLabel="Delete"
        message={deleting ? `“${deleting.name}” will be removed. A profile still in use cannot be deleted.` : ''}
      />
    </Card>
  )
}

/* Polling: collection settings and the pollers that do the collecting
   (formerly two pages, Polling and Pollers). Who sees what follows the API:
   the settings tabs are for admins (edit) and operators not limited to their
   groups (read only); data retention is admin-only; remote pollers and device
   placement are for admins (edit), operators and auditors (read only). */
const ALIASES = { global: 'defaults', critical: 'defaults', nodes: 'remote', assignments: 'remote', pollers: 'remote' }

function pollingTabs(user) {
  const admin = user?.role === 'admin'
  const settings = admin || (user?.role === 'operator' && !user?.restricted)
  return [
    settings && { key: 'defaults', label: 'Defaults', icon: Globe },
    settings && { key: 'profiles', label: 'Schedule profiles', icon: CalendarClock },
    admin && { key: 'retention', label: 'Data retention', icon: Database },
    ['admin', 'operator', 'auditor'].includes(user?.role) && { key: 'remote', label: 'Remote pollers', icon: ServerCog },
    ['admin', 'operator', 'auditor'].includes(user?.role) && { key: 'placement', label: 'Device placement', icon: Server },
  ].filter(Boolean)
}

export default function Polling() {
  const { user } = useAuth()
  const [params] = useSearchParams()
  const tabs = pollingTabs(user)
  const asked = params.get('tab')
  const wanted = ALIASES[asked] || asked
  const [tab, setTab] = useState(() => (tabs.some((t) => t.key === wanted) ? wanted : tabs[0]?.key))
  const readOnly = user?.role !== 'admin'
  useEffect(() => {
    const anchor = { critical: 'critical-polling', assignments: 'assignments' }[asked]
    if (anchor) setTimeout(() => document.getElementById(anchor)?.scrollIntoView({ block: 'start' }), 400)
  }, [asked])
  if (!tabs.length) return <Navigate to="/" replace />
  return (
    <div className="space-y-4">
      <PageHeader
        title="Polling"
        subtitle={`How often each kind of data is collected, how long it is kept, and which poller collects it. Times are IST.${readOnly ? ' Read only.' : ''}`}
      />
      <Tabs items={tabs} value={tab} onChange={setTab} ariaLabel="Polling" />
      {tab === 'defaults' && (
        <div className="space-y-6">
          <section id="global-polling">
            <h2 className="ui-section-title mb-2" style={{ fontSize: 14 }}>Global defaults</h2>
            <PollingPanel scopeType="global" label="every device" />
          </section>
          <section id="critical-polling">
            <h2 className="ui-section-title mb-2" style={{ fontSize: 14 }}>Critical devices</h2>
            <p className="ui-meta mb-2">Devices marked critical (the same marker Thresholds uses) get these instead of the global defaults.</p>
            <PollingPanel scopeType="critical" label="devices marked critical" />
          </section>
        </div>
      )}
      {tab === 'profiles' && <Profiles canEdit={!readOnly && !user?.restricted} />}
      {tab === 'retention' && <RetentionPanel />}
      {tab === 'remote' && <Pollers view="remote" />}
      {tab === 'placement' && <Pollers view="placement" />}
    </div>
  )
}

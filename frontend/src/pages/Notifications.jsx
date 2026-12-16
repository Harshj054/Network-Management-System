import { useCallback, useEffect, useState } from 'react'
import { BellRing, FlaskConical, ListChecks, Pencil, Plus, ScrollText, Trash2 } from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import ChannelEditor from '../components/notifications/ChannelEditor'
import PolicyEditor from '../components/notifications/PolicyEditor'
import { AlertSoundPrefs } from '../components/notifications/AlertSounds'
import { useSearchParams } from 'react-router-dom'
import {
  ActionMenu, Button, Callout, ConfirmDialog, EmptyState, ErrorState, Modal, PageHeader,
  TableContainer, TableSkeleton, TableToolbar, Tabs, Tag, friendlyError, useToast,
} from '../components/ui'
import { fmtIst } from '../components/polling/polling'

/* Notifications (Task 5.1, RFP #14, #22, #11): channels, policies and the
   delivery log for administrators; everyone sets their own alert sounds.
   Email and SMS are reserved slots, not implemented. */

function useList(url, enabled = true) {
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const load = useCallback(() => {
    if (!enabled) return
    api.get(url).then((r) => { setRows(r.data); setError(null) }).catch((e) => setError(friendlyError(e)))
  }, [url, enabled])
  useEffect(() => { load() }, [load])
  return { rows, error, load }
}

function DeleteConfirm({ target, url, onDone, onClose, what }) {
  const toast = useToast()
  const [busy, setBusy] = useState(false)
  const go = async () => {
    setBusy(true)
    try { await api.delete(url); toast.success(`${what} deleted`); onDone(); onClose() } catch (err) {
      toast.error('Unable to delete', friendlyError(err))
    } finally { setBusy(false) }
  }
  return <ConfirmDialog open={Boolean(target)} onClose={onClose} onConfirm={go} loading={busy}
                        title={`Delete “${target?.name}”?`} confirmLabel="Delete" message={`The ${what.toLowerCase()} is removed.`} />
}

const STATUS_TONE = { sent: 'success', failed: 'danger', throttled: 'warning', skipped: 'neutral', pending: 'accent' }

function TestResult({ result, onClose }) {
  return (
    <Modal open={Boolean(result)} onClose={onClose} icon={FlaskConical} title={`Test: ${result?.name || ''}`}
           footer={<Button onClick={onClose}>Close</Button>}>
      {result && (
        <div className="space-y-2">
          <Tag tone={STATUS_TONE[result.status] || 'neutral'}>{result.status}</Tag>
          {result.error && <Callout tone="danger">{result.error}</Callout>}
          {result.result && (
            <pre className="diag-output" style={{ maxHeight: 240 }}>{JSON.stringify(result.result, null, 2)}</pre>
          )}
          {['popup', 'audio'].includes(result.kind) && result.status === 'sent' && (
            <p className="ui-meta m-0">Sent to you: it should appear (or sound) in a moment.</p>
          )}
        </div>
      )}
    </Modal>
  )
}

function Channels({ list, registry }) {
  const toast = useToast()
  const [editing, setEditing] = useState(null)
  const [del, setDel] = useState(null)
  const [testing, setTesting] = useState(null)
  const [result, setResult] = useState(null)
  const label = (k) => registry?.kinds?.find((x) => x.key === k)?.label || k
  const test = async (c) => {
    setTesting(c.id)
    try {
      const r = await api.post(`/notifications/channels/${c.id}/test`)
      setResult({ ...r.data, name: c.name, kind: c.kind })
    } catch (err) { toast.error('Test failed', friendlyError(err)) } finally { setTesting(null) }
  }
  const summary = (c) => {
    const k = c.config || {}
    if (c.kind === 'script') return `${k.script} ${(k.args || []).join(' ')}`
    if (c.kind === 'snmp_trap') return `${k.host}:${k.port}`
    if (c.kind === 'webhook') return `${k.method} ${k.url} (${(k.format || 'json').toUpperCase()})`
    return k.title || registry?.default_title || ''
  }
  return (
    <>
      <Callout tone="info" icon={BellRing} className="mb-3">
        Email and SMS are reserved channel kinds and are not implemented in this version.
      </Callout>
      <TableToolbar><Button className="ml-auto" variant="primary" icon={Plus} onClick={() => setEditing('new')}>New channel</Button></TableToolbar>
      <TableContainer attached>
        {list.error ? <ErrorState description={list.error} onRetry={list.load} /> : !list.rows ? <TableSkeleton rows={3} columns={4} /> : (
          <table className="ui-table">
            <thead><tr><th>Channel</th><th>Kind</th><th>Sends</th><th>Used by</th><th className="ui-cell-actions">Actions</th></tr></thead>
            <tbody>
              {list.rows.length === 0 ? (
                <tr><td colSpan={5} style={{ height: 'auto' }}><EmptyState icon={BellRing} title="No channels" description="A channel is one way of telling someone: a pop-up, a sound, a script, a trap or a webhook." /></td></tr>
              ) : list.rows.map((c) => (
                <tr key={c.id} style={{ opacity: c.enabled ? 1 : 0.6 }}>
                  <td className="ui-cell-primary">{c.name}<span className="ui-meta block">{c.description || (c.enabled ? '' : 'disabled')}</span></td>
                  <td className="text-[12px]">{label(c.kind)}{c.has_secret && <span className="ui-meta block">secret stored</span>}</td>
                  <td className="text-[12px] font-mono" style={{ wordBreak: 'break-all' }}>{summary(c)}</td>
                  <td className="text-[12px]">{c.used_by.length ? c.used_by.join(', ') : <span className="ui-meta">no policy</span>}</td>
                  <td className="ui-cell-actions">
                    <ActionMenu label={`Actions for ${c.name}`} items={[
                      { label: testing === c.id ? 'Testing…' : 'Send a test', icon: FlaskConical, onSelect: () => test(c) },
                      { label: 'Edit', icon: Pencil, onSelect: () => setEditing(c) },
                      { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setDel(c) },
                    ]} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </TableContainer>
      {editing && <ChannelEditor channel={editing === 'new' ? null : editing} registry={registry}
                                 onClose={() => setEditing(null)} onSaved={list.load} />}
      <DeleteConfirm target={del} url={`/notifications/channels/${del?.id}`} what="Channel" onDone={list.load} onClose={() => setDel(null)} />
      <TestResult result={result} onClose={() => setResult(null)} />
    </>
  )
}

const DAY = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
const windowText = (w) => `${w.days.length === 7 ? 'Every day' : w.days.map((d) => DAY[d]).join(' ')} ${w.start}–${w.end}`

function Policies({ registry, channels, users, teams }) {
  const list = useList('/notifications/policies')
  const [editing, setEditing] = useState(null)
  const [del, setDel] = useState(null)
  const chan = (id) => channels.rows?.find((c) => c.id === id)?.name || `#${id}`
  return (
    <>
      <TableToolbar>
        <span className="ui-meta">Tried by priority (lowest first). Times are IST.</span>
        <Button className="ml-auto" variant="primary" icon={Plus} onClick={() => setEditing('new')}
                disabled={!channels.rows?.length}>New policy</Button>
      </TableToolbar>
      <TableContainer attached>
        {list.error ? <ErrorState description={list.error} onRetry={list.load} /> : !list.rows ? <TableSkeleton rows={3} columns={5} /> : (
          <table className="ui-table">
            <thead><tr><th style={{ width: 70 }}>Priority</th><th>Policy</th><th>Matches</th><th>When</th><th>Steps</th><th className="ui-cell-actions">Actions</th></tr></thead>
            <tbody>
              {list.rows.length === 0 ? (
                <tr><td colSpan={6} style={{ height: 'auto' }}><EmptyState icon={ListChecks} title="No policies"
                  description={channels.rows?.length ? 'A policy decides which alarms notify whom, when and how.' : 'Create a channel first.'} /></td></tr>
              ) : list.rows.map((p) => (
                <tr key={p.id} style={{ opacity: p.enabled ? 1 : 0.6 }}>
                  <td className="ui-num">{p.priority}</td>
                  <td className="ui-cell-primary">
                    {p.name} {p.enabled && <Tag tone={p.active_now ? 'success' : 'neutral'}>{p.active_now ? 'active now' : 'outside hours'}</Tag>}
                    <span className="ui-meta block">{!p.enabled ? 'disabled' : p.stop_on_match ? 'stops the search when it matches' : ''}</span>
                  </td>
                  <td className="text-[12px]">
                    {p.scope_label}
                    <span className="ui-meta block">
                      {[p.severities?.join('/'), p.sources?.join('/'), p.categories?.join('/')].filter(Boolean).join(' · ') || 'any alarm'} · on {p.on_events.join(', ')}
                    </span>
                  </td>
                  <td className="text-[12px]">{p.schedule.length ? p.schedule.map((w, i) => <div key={i}>{windowText(w)}</div>) : 'Always'}</td>
                  <td className="text-[12px]">
                    {p.steps.map((s, i) => (
                      <div key={i}>{i === 0 ? 'Now' : `+${s.delay_minutes} min`}: {s.channel_ids.map(chan).join(', ')}</div>
                    ))}
                    {(p.throttle_minutes > 0 || p.max_per_hour) && (
                      <span className="ui-meta block">
                        {[p.throttle_minutes ? `1 per device / ${p.throttle_minutes} min` : null, p.max_per_hour ? `max ${p.max_per_hour}/h` : null].filter(Boolean).join(' · ')}
                      </span>
                    )}
                  </td>
                  <td className="ui-cell-actions">
                    <ActionMenu label={`Actions for ${p.name}`} items={[
                      { label: 'Edit', icon: Pencil, onSelect: () => setEditing(p) },
                      { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setDel(p) },
                    ]} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </TableContainer>
      {editing && <PolicyEditor policy={editing === 'new' ? null : editing} registry={registry} channels={channels.rows || []}
                                users={users} teams={teams.rows || []} onClose={() => setEditing(null)} onSaved={list.load} />}
      <DeleteConfirm target={del} url={`/notifications/policies/${del?.id}`} what="Policy" onDone={list.load} onClose={() => setDel(null)} />
    </>
  )
}

function DeliveryLog() {
  const [status, setStatus] = useState('')
  const [hours, setHours] = useState(24)
  const [alertId, setAlertId] = useState('')
  const qs = new URLSearchParams({ hours: String(hours), limit: '500' })
  if (status) qs.set('status', status)
  if (alertId) qs.set('alert_id', alertId)
  const list = useList(`/notifications/log?${qs}`)
  return (
    <>
      <TableToolbar>
        <select className="ui-select" style={{ width: 140 }} value={status} aria-label="Status" onChange={(e) => setStatus(e.target.value)}>
          <option value="">Any status</option>
          {['sent', 'failed', 'throttled', 'skipped', 'pending'].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select className="ui-select" style={{ width: 150 }} value={hours} aria-label="Period" onChange={(e) => setHours(Number(e.target.value))}>
          <option value={1}>Last hour</option><option value={24}>Last 24 hours</option><option value={168}>Last 7 days</option><option value={720}>Last 30 days</option>
        </select>
        <input className="ui-input ui-num" style={{ width: 120 }} placeholder="Alarm #" value={alertId} aria-label="Alarm number"
               onChange={(e) => setAlertId(e.target.value.replace(/\D/g, ''))} />
        <Button className="ml-auto" onClick={list.load}>Refresh</Button>
      </TableToolbar>
      <TableContainer attached>
        {list.error ? <ErrorState description={list.error} onRetry={list.load} /> : !list.rows ? <TableSkeleton rows={6} columns={8} /> : (
          <table className="ui-table ui-table-dense">
            <thead><tr><th>When</th><th>Policy</th><th>Channel</th><th>Event</th><th>Alarm</th><th>Status</th><th>Tries</th><th>Detail</th></tr></thead>
            <tbody>
              {list.rows.length === 0 ? (
                <tr><td colSpan={8} style={{ height: 'auto' }}><EmptyState icon={ScrollText} title="Nothing delivered in this period" /></td></tr>
              ) : list.rows.map((r) => (
                <tr key={r.id}>
                  <td className="ui-num whitespace-nowrap text-[12px]">{fmtIst(r.at)}</td>
                  <td className="text-[12px]">{r.policy_name || (r.event === 'test' ? '(test)' : '—')}</td>
                  <td className="text-[12px]">{r.channel_name || '—'}<span className="ui-meta block">{r.kind}</span></td>
                  <td className="text-[12px]">{r.event}{r.step ? ` · escalation ${r.step}` : ''}</td>
                  <td className="ui-num text-[12px]">{r.alert_id ? `#${r.alert_id}` : '—'}</td>
                  <td><Tag tone={STATUS_TONE[r.status] || 'neutral'}>{r.status}</Tag></td>
                  <td className="ui-num">{r.attempts}</td>
                  <td className="text-[12px]" style={{ wordBreak: 'break-word', maxWidth: 360 }}>
                    {r.error || (r.result?.delivered_to ? `to ${r.result.delivered_to.length} person(s)${r.result.muted?.length ? `, ${r.result.muted.length} muted` : ''}` : r.result?.status ? `HTTP ${r.result.status}` : r.result?.to || '')}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </TableContainer>
    </>
  )
}

export default function Notifications() {
  const { user } = useAuth()
  const admin = user?.role === 'admin'
  const [params] = useSearchParams()
  // "My alert sounds" moved to the account menu; old ?tab=sounds links and
  // non-administrators still get the same settings here.
  const soundsOnly = !admin || params.get('tab') === 'sounds'
  const [tab, setTab] = useState(() => (['channels', 'policies', 'log'].includes(params.get('tab')) ? params.get('tab') : 'channels'))
  const [registry, setRegistry] = useState(null)
  const channels = useList('/notifications/channels', admin)
  const teams = useList('/teams', admin)
  const [users, setUsers] = useState([])
  useEffect(() => {
    if (!admin) return
    api.get('/notifications/registry').then((r) => setRegistry(r.data)).catch(() => {})
    api.get('/users').then((r) => setUsers(r.data || [])).catch(() => {})
  }, [admin])
  if (soundsOnly) {
    return (
      <div className="anim-fade-up">
        <PageHeader title="My alert sounds" subtitle="How alarm notifications sound for you. Also in the account menu at the bottom of the sidebar." />
        <AlertSoundPrefs />
      </div>
    )
  }
  return (
    <div className="anim-fade-up">
      <PageHeader title="Notifications"
                  subtitle="Who is told about alarms, when, and how: pop-ups, sounds, scripts, SNMP traps and webhooks. Your own alert sounds are in the account menu." />
      <Tabs ariaLabel="Notification settings" value={tab} onChange={setTab} className="mb-4" items={[
        { key: 'channels', label: 'Channels', icon: BellRing },
        { key: 'policies', label: 'Policies', icon: ListChecks },
        { key: 'log', label: 'Delivery log', icon: ScrollText },
      ]} />
      {tab === 'channels' && <Channels list={channels} registry={registry} />}
      {tab === 'policies' && <Policies registry={registry} channels={channels} users={users} teams={teams} />}
      {tab === 'log' && <DeliveryLog />}
    </div>
  )
}

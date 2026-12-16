import { useEffect, useState } from 'react'
import { Gauge, StickyNote, UserPlus } from 'lucide-react'
import api from '../../api'
import { fmtIst } from '../polling/polling'
import { Button, Callout, Modal, SelectField, TextField, Tag, friendlyError, useToast } from '../ui'

/* Alarm workflow on the Alerts page (Task 4.4): lifecycle, owner, deadlines,
   the activity timeline, and the assign / impact / note dialogs. */

const LIFECYCLE = {
  new: { tone: 'danger', label: 'New' },
  acknowledged: { tone: 'warning', label: 'Acknowledged' },
  assigned: { tone: 'accent', label: 'Assigned' },
  resolved: { tone: 'success', label: 'Resolved' },
}

function relTime(iso) {
  if (!iso) return ''
  const ms = Date.parse(iso) - Date.now()
  const a = Math.abs(ms) / 60000
  const txt = a < 60 ? `${Math.round(a)} min` : a < 2880 ? `${Math.round(a / 60)} h` : `${Math.round(a / 1440)} d`
  return ms >= 0 ? `in ${txt}` : `${txt} ago`
}

export function WorkflowCell({ alert }) {
  const lc = LIFECYCLE[alert.lifecycle] || LIFECYCLE.new
  const owner = [alert.team_name, alert.assignee_name].filter(Boolean).join(' · ')
  return (
    <div className="text-[12px] space-y-0.5">
      <span className="inline-flex items-center gap-1 flex-wrap">
        <Tag tone={lc.tone}>{lc.label}</Tag>
        {alert.impact && <Tag title="Impact">{alert.impact}</Tag>}
      </span>
      {owner
        ? <span className="block">{owner}</span>
        : alert.acknowledged_by_name ? <span className="block ui-meta">ack. {alert.acknowledged_by_name}</span> : null}
      {alert.overdue_at
        ? <Tag tone="danger" title={`Due ${fmtIst(alert.due_at)}`}>Overdue</Tag>
        : alert.response_overdue
          ? <Tag tone="warning" title={`Response was due ${fmtIst(alert.response_due_at)}`}>Response overdue</Tag>
          : alert.due_at ? <span className="ui-meta block" title={fmtIst(alert.due_at)}>due {relTime(alert.due_at)}</span> : null}
    </div>
  )
}

const KIND_LABEL = {
  raised: 'Raised', acknowledged: 'Acknowledged', unacknowledged: 'Acknowledgement removed',
  assigned: 'Assigned', unassigned: 'Unassigned', note: 'Note', impact: 'Impact changed',
  overdue: 'Overdue', response_overdue: 'Response overdue', resolved: 'Resolved',
  cleared_by_hand: 'Cleared by hand', stakeholders: 'Stakeholders',
}

function detailText(a, teams) {
  const d = a.detail || {}
  const team = (id) => teams[id] || `team #${id}`
  switch (a.kind) {
    case 'raised':
      return `${d.severity || ''} · impact ${d.impact || '—'}${d.due_at ? ` · resolve by ${fmtIst(d.due_at)}` : ''}`
    case 'assigned':
      return [d.team_id && team(d.team_id), d.user_id && `person #${d.user_id}`, d.rule && `by rule “${d.rule}”`, d.taken && 'taken']
        .filter(Boolean).join(' · ')
    case 'impact':
      return `${d.from || '—'} → ${d.to}${d.due_at ? ` · resolve by ${fmtIst(d.due_at)}` : ''}`
    case 'overdue':
      return d.due_at ? `was due ${fmtIst(d.due_at)}` : ''
    case 'response_overdue':
      return d.response_due_at ? `response was due ${fmtIst(d.response_due_at)}` : ''
    case 'resolved':
      return [d.message, d.met_deadline === true && 'within deadline',
        d.met_deadline === false && `late by ${Math.round((d.late_by_seconds || 0) / 60)} min`].filter(Boolean).join(' · ')
    case 'stakeholders':
      return `On ${d.event}: should be told ${[(d.users || []).length && `${d.users.length} person(s)`,
        (d.teams || []).map(team).join(', ')].filter(Boolean).join(' · ') || 'nobody'} (not sent — delivery is Phase 5)`
    default:
      return ''
  }
}

export function ActivityTimeline({ alertId, version }) {
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const [teams, setTeams] = useState({})
  useEffect(() => {
    let cancelled = false
    api.get(`/alerts/${alertId}/activity`)
      .then((r) => { if (!cancelled) { setRows(r.data); setError(null) } })
      .catch((e) => { if (!cancelled) setError(friendlyError(e)) })
    return () => { cancelled = true }
  }, [alertId, version])
  useEffect(() => {
    api.get('/teams').then((r) => setTeams(Object.fromEntries((r.data || []).map((t) => [t.id, t.name])))).catch(() => {})
  }, [])
  if (error) return <Callout tone="danger">{error}</Callout>
  if (!rows) return <span className="ui-meta">Loading activity…</span>
  if (!rows.length) return <span className="ui-meta">No activity recorded (alarms from before the workflow have none).</span>
  return (
    <ol className="space-y-1" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
      {rows.map((a) => (
        <li key={a.id} className="flex gap-2 text-[12px]">
          <span className="ui-num ui-meta" style={{ minWidth: 130 }}>{fmtIst(a.at)}</span>
          <span style={{ minWidth: 130, fontWeight: 500 }}>{KIND_LABEL[a.kind] || a.kind}</span>
          <span className="ui-meta" style={{ minWidth: 80 }}>{a.actor}</span>
          <span className="flex-1">{a.note && <span style={{ color: 'var(--text-primary)' }}>“{a.note}” </span>}
            <span className="ui-meta">{detailText(a, teams)}</span></span>
        </li>
      ))}
    </ol>
  )
}

/** kind: 'assign' | 'impact' | 'note' */
export function WorkflowDialog({ kind, alert, onClose, onDone }) {
  const toast = useToast()
  const [teams, setTeams] = useState([])
  const [teamId, setTeamId] = useState(alert.assignee_team_id ?? '')
  const [userId, setUserId] = useState(alert.assignee_user_id ?? '')
  const [impact, setImpact] = useState(alert.impact || 'medium')
  const [note, setNote] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (kind === 'assign') api.get('/teams').then((r) => setTeams(r.data || [])).catch(() => {}) }, [kind])
  const team = teams.find((t) => String(t.id) === String(teamId))
  const people = team ? team.members
    : Object.values(Object.fromEntries(teams.flatMap((t) => t.members).map((m) => [m.user_id, m])))

  const submit = async () => {
    setError(''); setBusy(true)
    try {
      if (kind === 'assign') {
        await api.post(`/alerts/${alert.id}/assign`, {
          team_id: teamId ? Number(teamId) : null, user_id: userId ? Number(userId) : null, note: note.trim() || null,
        })
        toast.success(teamId || userId ? 'Alarm assigned' : 'Alarm unassigned')
      } else if (kind === 'impact') {
        await api.post(`/alerts/${alert.id}/impact`, { impact, recompute_deadlines: true })
        toast.success('Impact changed', 'Deadlines moved to match.')
      } else {
        if (!note.trim()) { setError('Write a note.'); setBusy(false); return }
        await api.post(`/alerts/${alert.id}/note`, { note: note.trim() })
        toast.success('Note added')
      }
      onDone?.(); onClose()
    } catch (err) { setError(friendlyError(err)) } finally { setBusy(false) }
  }
  const meta = {
    assign: { icon: UserPlus, title: 'Assign alarm', label: 'Assign' },
    impact: { icon: Gauge, title: 'Set impact', label: 'Set impact' },
    note: { icon: StickyNote, title: 'Add a note', label: 'Add note' },
  }[kind]
  return (
    <Modal open onClose={onClose} icon={meta.icon} title={meta.title} description={alert.message}
           footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
             <Button variant="primary" loading={busy} onClick={submit}>{meta.label}</Button></>}>
      <div className="space-y-3">
        {error && <Callout tone="danger">{error}</Callout>}
        {kind === 'assign' && (
          <>
            <SelectField label="Team" value={teamId} onChange={(e) => { setTeamId(e.target.value); setUserId('') }}>
              <option value="">No team</option>
              {teams.filter((t) => t.enabled).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </SelectField>
            <SelectField label="Person" value={userId} onChange={(e) => setUserId(e.target.value)}
                         help={team ? 'Members of the chosen team.' : 'People in any team.'}>
              <option value="">Nobody in particular</option>
              {people.map((m) => <option key={m.user_id} value={m.user_id}>{m.username}{m.role === 'lead' ? ' (lead)' : ''}</option>)}
            </SelectField>
          </>
        )}
        {kind === 'impact' && (
          <SelectField label="Impact" value={impact} onChange={(e) => setImpact(e.target.value)}
                       help="Response and resolution deadlines follow the policy for this severity and impact, counted from when the alarm was raised.">
            <option value="high">High</option>
            <option value="medium">Medium</option>
            <option value="low">Low</option>
          </SelectField>
        )}
        {(kind === 'note' || kind === 'assign') && (
          <TextField label={kind === 'note' ? 'Note' : 'Note (optional)'} value={note} maxLength={4000}
                     onChange={(e) => setNote(e.target.value)} />
        )}
      </div>
    </Modal>
  )
}

import { useCallback, useEffect, useState } from 'react'
import { Clock, Megaphone, Pencil, Plus, Save, Settings2, Trash2, Users, Workflow } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { PipelineSettings } from './AlarmSettings'
import api from '../api'
import { TeamEditor, ScopedRuleEditor } from '../components/workflow/RuleEditors'
import {
  ActionMenu, Button, Callout, ConfirmDialog, EmptyState, ErrorState, PageHeader, SeverityBadge,
  TableContainer, TableSkeleton, TableToolbar, Tabs, Tag, friendlyError, useToast,
} from '../components/ui'
import { IMPACTS, SEVERITIES } from '../components/rules/constants'

/* Alarm workflow settings (Task 4.4, RFP #16, #11): teams, assignment rules,
   deadlines by severity and impact, and stakeholder rules. */

function useList(url) {
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const load = useCallback(() => {
    api.get(url).then((r) => { setRows(r.data); setError(null) }).catch((e) => setError(friendlyError(e)))
  }, [url])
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

function Teams({ teams, users }) {
  const [editing, setEditing] = useState(null)
  const [del, setDel] = useState(null)
  return (
    <>
      <TableToolbar><Button className="ml-auto" variant="primary" icon={Plus} onClick={() => setEditing('new')}>New team</Button></TableToolbar>
      <TableContainer attached>
        {teams.error ? <ErrorState description={teams.error} onRetry={teams.load} /> : !teams.rows ? <TableSkeleton rows={3} columns={4} /> : (
          <table className="ui-table">
            <thead><tr><th>Team</th><th>Members</th><th>Open alarms</th><th className="ui-cell-actions">Actions</th></tr></thead>
            <tbody>
              {teams.rows.length === 0 ? (
                <tr><td colSpan={4} style={{ height: 'auto' }}><EmptyState icon={Users} title="No teams" description="Make one to assign alarms to." /></td></tr>
              ) : teams.rows.map((t) => (
                <tr key={t.id} style={{ opacity: t.enabled ? 1 : 0.6 }}>
                  <td className="ui-cell-primary">{t.name}<span className="ui-meta block">{t.description || ''}</span></td>
                  <td className="text-[12px]">{t.members.map((m) => (
                    <Tag key={m.id} tone={m.role === 'lead' ? 'accent' : 'neutral'} className="mr-1">{m.username}{m.role === 'lead' ? ' · lead' : ''}</Tag>
                  ))}{!t.members.length && <span className="ui-meta">nobody</span>}</td>
                  <td className="ui-num">{t.open_alarms}</td>
                  <td className="ui-cell-actions">
                    <ActionMenu label={`Actions for ${t.name}`} items={[
                      { label: 'Edit', icon: Pencil, onSelect: () => setEditing(t) },
                      { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setDel(t) },
                    ]} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </TableContainer>
      {editing && <TeamEditor team={editing === 'new' ? null : editing} users={users} onClose={() => setEditing(null)} onSaved={teams.load} />}
      <DeleteConfirm target={del} url={`/teams/${del?.id}`} what="Team" onDone={teams.load} onClose={() => setDel(null)} />
    </>
  )
}

function Rules({ kind, teams, users }) {
  const base = kind === 'assignment' ? '/workflow/assignment-rules' : '/workflow/stakeholder-rules'
  const list = useList(base)
  const [editing, setEditing] = useState(null)
  const [del, setDel] = useState(null)
  const who = (r) => [r.team_name && `Team ${r.team_name}`, r.user_name].filter(Boolean).join(' · ')
  return (
    <>
      {kind === 'stakeholder' && (
        <Callout tone="info" icon={Megaphone} className="mb-3">
          Stakeholder rules record on each alarm's timeline who should be told. Nothing is emailed or texted:
          delivery comes with notifications in Phase 5.
        </Callout>
      )}
      <TableToolbar>
        {kind === 'assignment' && <span className="ui-meta">First match by priority (lowest first) assigns a new alarm.</span>}
        <Button className="ml-auto" variant="primary" icon={Plus} onClick={() => setEditing('new')}>New rule</Button>
      </TableToolbar>
      <TableContainer attached>
        {list.error ? <ErrorState description={list.error} onRetry={list.load} /> : !list.rows ? <TableSkeleton rows={3} columns={5} /> : (
          <table className="ui-table">
            <thead><tr>
              {kind === 'assignment' && <th style={{ width: 70 }}>Priority</th>}
              <th>Rule</th><th>Applies to</th><th>Matches</th><th>{kind === 'assignment' ? 'Assigns to' : 'Should be told'}</th>
              <th className="ui-cell-actions">Actions</th>
            </tr></thead>
            <tbody>
              {list.rows.length === 0 ? (
                <tr><td colSpan={6} style={{ height: 'auto' }}><EmptyState icon={Workflow} title="No rules" /></td></tr>
              ) : list.rows.map((r) => (
                <tr key={r.id} style={{ opacity: r.enabled ? 1 : 0.6 }}>
                  {kind === 'assignment' && <td className="ui-num">{r.priority}</td>}
                  <td className="ui-cell-primary">{r.name}{!r.enabled && <span className="ui-meta block">disabled</span>}</td>
                  <td className="text-[12px]">{r.scope_label}</td>
                  <td className="text-[12px]">
                    {[r.severities?.join('/'), r.sources?.join('/'), r.categories?.join('/')].filter(Boolean).join(' · ') || 'any alarm'}
                    {kind === 'stakeholder' && <span className="ui-meta block">on {r.on_events.join(', ')}</span>}
                    {kind === 'assignment' && r.set_impact && <span className="ui-meta block">impact {r.set_impact}</span>}
                  </td>
                  <td className="text-[12px]">{who(r)}</td>
                  <td className="ui-cell-actions">
                    <ActionMenu label={`Actions for ${r.name}`} items={[
                      { label: 'Edit', icon: Pencil, onSelect: () => setEditing(r) },
                      { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setDel(r) },
                    ]} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </TableContainer>
      {editing && <ScopedRuleEditor kind={kind} rule={editing === 'new' ? null : editing} teams={teams.rows || []} users={users}
                                    onClose={() => setEditing(null)} onSaved={list.load} />}
      <DeleteConfirm target={del} url={`${base}/${del?.id}`} what="Rule" onDone={list.load} onClose={() => setDel(null)} />
    </>
  )
}

const fmtMin = (m) => (m % 1440 === 0 ? `${m / 1440} d` : m % 60 === 0 ? `${m / 60} h` : `${m} min`)

function Deadlines() {
  const list = useList('/workflow/deadlines')
  if (list.error) return <ErrorState description={list.error} onRetry={list.load} />
  if (!list.rows) return <TableSkeleton rows={4} columns={4} />
  return <DeadlineGrid rows={list.rows} onSaved={list.load} />
}

function DeadlineGrid({ rows, onSaved }) {
  const toast = useToast()
  const [grid, setGrid] = useState(() => {
    const g = {}
    for (const s of SEVERITIES) for (const i of IMPACTS) g[`${s}|${i}`] = { response: '', resolution: '' }
    for (const p of rows) g[`${p.severity}|${p.impact}`] = { response: p.response_minutes, resolution: p.resolution_minutes }
    return g
  })
  const [busy, setBusy] = useState(false)
  const set = (k, f, v) => setGrid((g) => ({ ...g, [k]: { ...g[k], [f]: v } }))
  const save = async () => {
    const body = []
    for (const s of SEVERITIES) {
      for (const i of IMPACTS) {
        const c = grid[`${s}|${i}`]
        const resp = Number(c.response), res = Number(c.resolution)
        if (!resp || !res) { toast.error('Every cell needs both times', `${s} / ${i}`); return }
        if (res < resp) { toast.error('Resolution must be at least response', `${s} / ${i}`); return }
        body.push({ severity: s, impact: i, response_minutes: resp, resolution_minutes: res })
      }
    }
    setBusy(true)
    try { await api.put('/workflow/deadlines', body); toast.success('Deadlines saved', 'They apply to new alarms.'); onSaved() } catch (err) {
      toast.error('Unable to save', friendlyError(err))
    } finally { setBusy(false) }
  }
  return (
    <>
      <TableToolbar>
        <span className="ui-meta">Minutes from when the alarm is raised: respond (acknowledge) by, and resolve by. Changing impact on an alarm moves its deadlines.</span>
        <Button className="ml-auto" variant="primary" icon={Save} loading={busy} onClick={save}>Save deadlines</Button>
      </TableToolbar>
      <TableContainer attached>
        <table className="ui-table">
          <thead><tr><th>Severity</th>{IMPACTS.map((i) => <th key={i}>Impact {i}</th>)}</tr></thead>
          <tbody>
            {SEVERITIES.map((s) => (
              <tr key={s}>
                <td><SeverityBadge severity={s} /></td>
                {IMPACTS.map((i) => {
                  const k = `${s}|${i}`
                  return (
                    <td key={i}>
                      <div className="flex items-center gap-1 text-[12px]">
                        <input className="ui-input ui-num" style={{ width: 80 }} type="number" min={1} aria-label={`${s} ${i} response minutes`}
                               value={grid[k].response} onChange={(e) => set(k, 'response', e.target.value)} />
                        <span className="ui-meta">/</span>
                        <input className="ui-input ui-num" style={{ width: 90 }} type="number" min={1} aria-label={`${s} ${i} resolution minutes`}
                               value={grid[k].resolution} onChange={(e) => set(k, 'resolution', e.target.value)} />
                      </div>
                      <span className="ui-meta">
                        {grid[k].response ? fmtMin(Number(grid[k].response)) : '—'} / {grid[k].resolution ? fmtMin(Number(grid[k].resolution)) : '—'}
                      </span>
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </TableContainer>
    </>
  )
}

export default function WorkflowSettings() {
  const [params] = useSearchParams()
  const [tab, setTab] = useState(() => (
    ['teams', 'assignment', 'deadlines', 'stakeholders', 'general'].includes(params.get('tab')) ? params.get('tab') : 'teams'))
  const teams = useList('/teams')
  const [users, setUsers] = useState([])
  useEffect(() => { api.get('/users').then((r) => setUsers(r.data || [])).catch(() => {}) }, [])
  return (
    <div className="anim-fade-up">
      <PageHeader title="Alarm workflow"
                  subtitle="Who owns new alarms, how fast they must be answered and resolved, who should be told, and how alarms are raised and correlated" />
      <Tabs ariaLabel="Workflow settings" value={tab} onChange={setTab} className="mb-4" items={[
        { key: 'teams', label: 'Teams', icon: Users },
        { key: 'assignment', label: 'Assignment rules', icon: Workflow },
        { key: 'deadlines', label: 'Deadlines', icon: Clock },
        { key: 'stakeholders', label: 'Stakeholders', icon: Megaphone },
        { key: 'general', label: 'General', icon: Settings2 },
      ]} />
      {tab === 'teams' && <Teams teams={teams} users={users} />}
      {tab === 'assignment' && <Rules kind="assignment" teams={teams} users={users} />}
      {tab === 'deadlines' && <Deadlines />}
      {tab === 'stakeholders' && <Rules kind="stakeholder" teams={teams} users={users} />}
      {/* Raise/clear holds, flood control and parent correlation: formerly on the Alerts page's Settings tab. */}
      {tab === 'general' && <PipelineSettings />}
    </div>
  )
}

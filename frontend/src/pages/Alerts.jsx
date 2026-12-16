import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import {
  Bell, BellOff, CheckCircle2, ChevronDown, ChevronRight, Download, EyeOff, Gauge, History,
  Trash2, UserCheck, XCircle, RotateCcw, Hand, UserPlus, StickyNote, Inbox,
} from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import { useRealtime } from '../context/RealtimeContext'
import GroupSelect from '../components/subnets/GroupSelect'
import EventsTab from '../components/events/EventsTab'
import { ActivityTimeline, WorkflowCell, WorkflowDialog } from '../components/workflow/AlarmWorkflow'
import { CATEGORIES } from '../components/rules/constants'
import {
  ActionMenu, Button, Callout, ConfirmDialog, EmptyState, ErrorState, PageHeader, SearchInput, SegmentedControl,
  SeverityBadge, SEVERITY_ORDER, SEVERITY_META, TableContainer, TableFooter,
  TableSkeleton, TableToolbar, Tabs, Tag, Value, friendlyError, useToast,
} from '../components/ui'
import { fmtIst } from '../components/polling/polling'
import { downloadCsv } from '../utils/format'

/* Alarms (RFP #10, #11, #13). Active is what needs attention now; Suppressed
   is what the pipeline is holding back and why; History is everything. */

const SOURCES = [
  { key: 'threshold', label: 'Threshold' },
  { key: 'availability', label: 'Availability' },
  { key: 'syslog', label: 'Syslog' },
  { key: 'rule', label: 'Legacy rule' },
  { key: 'flood', label: 'Flood summary' },
  { key: 'sla', label: 'SLA' },
  { key: 'link', label: 'Link' },
  { key: 'engine', label: 'Rule engine' },
  { key: 'baseline', label: 'Dynamic threshold' },
  { key: 'event', label: 'Third-party event' },
]
/* The API names the reason ("Maintenance: <window>"); a raw "window:<id>"
   marker only reaches here from an older backend. */
const isWindow = (v) => v === 'window' || String(v || '').startsWith('window:')
function suppressedText(a) {
  if (isWindow(a.suppressed_reason)) return 'Maintenance window'
  return a.suppressed_reason || (isWindow(a.suppressed_by) ? 'Maintenance window' : a.suppressed_by)
}
const SOURCE_LABEL = Object.fromEntries(SOURCES.map((s) => [s.key, s.label]))
const CLEARED_LABEL = {
  condition: 'Condition cleared', manual: 'Cleared by hand',
  parent_cleared: 'Cleared with parent', expired: 'Expired',
}
const PAGE = 100
/* datetime-local has no timezone; the form is in IST, so the offset is ours. */
const asIst = (v) => (v ? `${v}:00+05:30` : undefined)

function groupIdOf(value) {
  const m = /^g:(\d+)/.exec(value || '')
  return m ? Number(m[1]) : undefined
}

function SeverityChips({ value, onChange }) {
  const toggle = (s) => onChange(value.includes(s) ? value.filter((x) => x !== s) : [...value, s])
  return (
    <span className="inline-flex items-center gap-1" role="group" aria-label="Severity filter">
      {SEVERITY_ORDER.map((s) => {
        const on = value.includes(s)
        const m = SEVERITY_META[s]
        return (
          <button
            key={s} type="button" aria-pressed={on} onClick={() => toggle(s)}
            className="ui-badge"
            style={{
              cursor: 'pointer', border: `1px solid ${on ? m.fg : 'var(--border)'}`,
              background: on ? m.bg : 'transparent', color: on ? m.fg : 'var(--text-secondary)',
            }}
          >
            {m.label}
          </button>
        )
      })}
    </span>
  )
}

function DeviceLink({ alert }) {
  if (!alert.device_id) return <span className="ui-meta">{alert.device_label || 'Whole estate'}</span>
  return (
    <Link to={`/inventory/${alert.device_id}`} className="text-[12.5px] font-medium"
          style={{ color: 'var(--accent-text)' }}>
      {alert.device_label || `Device #${alert.device_id}`}
    </Link>
  )
}

function Seen({ alert }) {
  const first = alert.first_seen_at || alert.triggered_at
  const last = alert.last_seen_at
  return (
    <span className="ui-num text-[12px]">
      {fmtIst(first)}
      {alert.count > 1 && last && last !== first && (
        <span className="block ui-meta">last {fmtIst(last)}</span>
      )}
    </span>
  )
}

/** The alarm's workflow timeline (Task 4.4), shown when its row is expanded. */
function ActivityRow({ alert, colSpan, version }) {
  return (
    <tr>
      <td colSpan={colSpan} style={{ background: 'var(--bg-hover)', height: 'auto', padding: '8px 16px 10px 40px' }}>
        <p className="ui-eyebrow mb-1.5">Activity</p>
        <ActivityTimeline alertId={alert.id} version={version} />
      </td>
    </tr>
  )
}

/** Children folded under a root cause, loaded when the row is expanded. */
function Children({ alert, colSpan }) {
  const [state, setState] = useState({ data: null, error: null })
  useEffect(() => {
    let cancelled = false
    api.get(`/alerts/${alert.id}`)
      .then((r) => { if (!cancelled) setState({ data: r.data, error: null }) })
      .catch((e) => { if (!cancelled) setState({ data: null, error: friendlyError(e) }) })
    return () => { cancelled = true }
  }, [alert.id])
  const kids = (state.data?.children || []).filter((k) => !k.resolved_at)
  return (
    <tr>
      <td colSpan={colSpan} style={{ background: 'var(--bg-hover)', height: 'auto', padding: '8px 16px 10px 40px' }}>
        <p className="ui-meta mb-2">
          {alert.children_count} alarm{alert.children_count === 1 ? '' : 's'} hidden behind
          {' '}<strong style={{ color: 'var(--text-primary)' }}>{alert.message}</strong>
        </p>
        {state.error && <Callout tone="danger">{state.error}</Callout>}
        {!state.data && !state.error && <span className="ui-meta">Loading…</span>}
        <ul className="space-y-1">
          {kids.map((k) => (
            <li key={k.id} className="flex items-center gap-2 text-[12.5px]">
              <SeverityBadge severity={k.severity} />
              <DeviceLink alert={k} />
              <span className="truncate flex-1" title={k.message} style={{ color: 'var(--text-primary)' }}>{k.message}</span>
              {k.count > 1 && <Tag>×{k.count}</Tag>}
              <span className="ui-meta ui-num">{fmtIst(k.triggered_at)}</span>
            </li>
          ))}
        </ul>
      </td>
    </tr>
  )
}

function OpenAlarmTable({ rows, suppressed, canChange, isAdmin, onAction, emptyHint, version, userId }) {
  const [open, setOpen] = useState(() => new Set())
  const toggle = (id) => setOpen((s) => {
    const n = new Set(s)
    if (n.has(id)) n.delete(id)
    else n.add(id)
    return n
  })
  const cols = 7
  return (
    <table className="ui-table">
      <thead>
        <tr>
          <th style={{ width: 28 }} aria-label="Expand" />
          <th style={{ width: 100 }} scope="col">Severity</th>
          <th scope="col">Device</th>
          <th scope="col">Message</th>
          <th style={{ width: 190 }} scope="col">Seen (IST)</th>
          <th style={{ width: 210 }} scope="col">{suppressed ? 'Why hidden' : 'Workflow'}</th>
          <th className="ui-cell-actions" scope="col">Actions</th>
        </tr>
      </thead>
      <tbody>
        {rows.length === 0 ? (
          <tr>
            <td colSpan={cols} style={{ height: 'auto' }}>
              <EmptyState
                icon={suppressed ? EyeOff : CheckCircle2}
                title={suppressed ? 'Nothing is suppressed' : 'No active alarms'}
                description={emptyHint}
              />
            </td>
          </tr>
        ) : rows.map((a) => {
          const hasKids = a.children_count > 0
          const isOpen = open.has(a.id)
          const items = []
          if (canChange && !suppressed) {
            if (a.assignee_user_id !== userId) items.push({ label: 'Take', icon: Hand, onSelect: () => onAction('take', a) })
            items.push({ label: 'Assign…', icon: UserPlus, onSelect: () => onAction('assign', a) })
            items.push({ label: 'Set impact…', icon: Gauge, onSelect: () => onAction('impact', a) })
          }
          if (canChange) items.push({ label: 'Add note…', icon: StickyNote, onSelect: () => onAction('note', a) })
          if (canChange && !suppressed) {
            items.push(a.acknowledged_at
              ? { label: 'Unacknowledge', icon: RotateCcw, onSelect: () => onAction('unack', a) }
              : { label: 'Acknowledge', icon: UserCheck, onSelect: () => onAction('ack', a) })
          }
          if (canChange && suppressed) items.push({ label: 'Unsuppress', icon: Bell, onSelect: () => onAction('unsuppress', a) })
          if (canChange) items.push({ label: 'Clear', icon: XCircle, onSelect: () => onAction('clear', a) })
          if (isAdmin) items.push({ label: 'Delete', icon: Trash2, danger: true, onSelect: () => onAction('delete', a) })
          return (
            <Fragment key={a.id}>
              <tr style={{ boxShadow: `inset 3px 0 0 ${SEVERITY_META[a.severity]?.bar || 'var(--border)'}` }}>
                <td>
                  {(
                    <button type="button" onClick={() => toggle(a.id)} aria-expanded={isOpen}
                            aria-label={isOpen ? 'Hide details' : 'Show activity and related alarms'}
                            style={{ background: 'none', border: 0, cursor: 'pointer', color: 'var(--text-secondary)' }}>
                      {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                    </button>
                  )}
                </td>
                <td><SeverityBadge severity={a.severity} /></td>
                <td><DeviceLink alert={a} /></td>
                <td className="ui-cell-primary" style={{ maxWidth: 460 }}>
                  <span className="flex items-center gap-1.5 min-w-0">
                    <span className="truncate" title={a.message}><Value>{a.message}</Value></span>
                    {a.count > 1 && <Tag>×{a.count}</Tag>}
                    {hasKids && <Tag tone="accent">{a.children_count} related hidden</Tag>}
                  </span>
                  <span className="ui-meta">{SOURCE_LABEL[a.source] || a.source}{a.category ? ` · ${a.category}` : ''}</span>
                </td>
                <td><Seen alert={a} /></td>
                <td>
                  {suppressed
                    ? <span className="text-[12px]">{suppressedText(a)}</span>
                    : <WorkflowCell alert={a} />}
                </td>
                <td className="ui-cell-actions">
                  <span className="inline-flex items-center gap-1 justify-end">
                    {canChange && !suppressed && !a.acknowledged_at && (
                      <Button size="sm" variant="ghost" icon={UserCheck} onClick={() => onAction('ack', a)}>
                        Acknowledge
                      </Button>
                    )}
                    {canChange && suppressed && (
                      <Button size="sm" variant="ghost" icon={Bell} onClick={() => onAction('unsuppress', a)}>
                        Unsuppress
                      </Button>
                    )}
                    {items.length > 0 && (
                      <span className="ui-row-action"><ActionMenu label="Alarm actions" items={items} /></span>
                    )}
                  </span>
                </td>
              </tr>
              {isOpen && <ActivityRow alert={a} colSpan={cols} version={version} />}
              {hasKids && isOpen && <Children alert={a} colSpan={cols} />}
            </Fragment>
          )
        })}
      </tbody>
    </table>
  )
}

function HistoryTable({ rows }) {
  return (
    <table className="ui-table">
      <thead>
        <tr>
          <th style={{ width: 100 }} scope="col">Severity</th>
          <th scope="col">Device</th>
          <th scope="col">Message</th>
          <th style={{ width: 170 }} scope="col">Raised (IST)</th>
          <th style={{ width: 170 }} scope="col">Cleared (IST)</th>
          <th style={{ width: 220 }} scope="col">State</th>
        </tr>
      </thead>
      <tbody>
        {rows.length === 0 ? (
          <tr><td colSpan={6} style={{ height: 'auto' }}>
            <EmptyState icon={History} title="No alarms in this range" description="Widen the dates or clear the filters." />
          </td></tr>
        ) : rows.map((a) => (
          <tr key={a.id}>
            <td><SeverityBadge severity={a.severity} /></td>
            <td><DeviceLink alert={a} /></td>
            <td className="ui-cell-primary" style={{ maxWidth: 420 }}>
              <span className="flex items-center gap-1.5 min-w-0">
                <span className="truncate" title={a.message}>{a.message}</span>
                {a.count > 1 && <Tag>×{a.count}</Tag>}
              </span>
              {a.clear_message && <span className="ui-meta block truncate" title={a.clear_message}>{a.clear_message}</span>}
            </td>
            <td className="ui-num text-[12px]">{fmtIst(a.first_seen_at || a.triggered_at)}</td>
            <td className="ui-num text-[12px]">{a.resolved_at ? fmtIst(a.resolved_at) : '—'}</td>
            <td className="text-[12px]">
              {a.state === 'cleared'
                ? <Tag>{CLEARED_LABEL[a.cleared_reason] || 'Cleared'}</Tag>
                : a.state === 'suppressed'
                  ? <Tag tone="warning">Suppressed</Tag>
                  : <Tag tone="danger">Active</Tag>}
              {a.suppressed_by && (
                <span className="ui-meta block" title={a.suppressed_by}>
                  {a.suppressed_reason && !isWindow(a.suppressed_reason) ? a.suppressed_reason : `Hidden: ${suppressedText(a)}`}
                </span>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

export default function Alerts() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const canChange = user?.role === 'admin' || user?.role === 'operator'
  const { alarmVersion, workflowVersion } = useRealtime()
  const toast = useToast()
  const navigate = useNavigate()

  const [searchParams] = useSearchParams()
  // Three tabs: Active (with a Suppressed pill), History and Events. The old
  // Suppressed, Rules and Settings tabs keep working as links: Suppressed is
  // the pill, legacy Rules moved to the Rules page and Settings to Alarm
  // workflow (General) and Maintenance (suppression rules).
  const [tab, setTab] = useState(() => {
    const t = searchParams.get('tab')
    return ['active', 'suppressed', 'history', 'events'].includes(t) ? t : 'active'
  })
  useEffect(() => {
    const t = searchParams.get('tab')
    if (t === 'rules') navigate('/rules#legacy-rules', { replace: true })
    else if (t === 'settings') navigate(isAdmin ? '/workflow?tab=general' : '/alerts', { replace: true })
  }, [searchParams, navigate, isAdmin])
  const [severity, setSeverity] = useState([])
  const [source, setSource] = useState('')
  const [group, setGroup] = useState('')
  const [groups, setGroups] = useState([])
  const [search, setSearch] = useState('')
  const [q, setQ] = useState('')
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [page, setPage] = useState(0)
  const [reload, setReload] = useState(0)
  const [counts, setCounts] = useState(null)
  const [result, setResult] = useState({ key: null, rows: [], total: 0, error: null })
  const [confirm, setConfirm] = useState(null)
  const [busy, setBusy] = useState(false)
  const [lifecycle, setLifecycle] = useState('')
  const [assigned, setAssigned] = useState('')
  const [overdue, setOverdue] = useState(false)
  const [category, setCategory] = useState('')
  const [dialog, setDialog] = useState(null)

  // Typing settles for 300 ms before it becomes a query.
  useEffect(() => {
    const t = setTimeout(() => { setQ(search.trim()); setPage(0) }, 300)
    return () => clearTimeout(t)
  }, [search])

  useEffect(() => {
    api.get('/subnet-groups').then((r) => setGroups(r.data || [])).catch(() => setGroups([]))
  }, [])

  // Live events arrive in bursts; one refresh per second is plenty.
  const liveVersion = `${alarmVersion}|${workflowVersion}`
  const lastVersion = useRef(liveVersion)
  useEffect(() => {
    if (liveVersion === lastVersion.current) return undefined
    const t = setTimeout(() => { lastVersion.current = liveVersion; setReload((n) => n + 1) }, 1000)
    return () => clearTimeout(t)
  }, [liveVersion])

  const groupId = groupIdOf(group)
  const listTab = ['active', 'suppressed', 'history'].includes(tab)

  const params = useMemo(() => {
    const p = {
      ...(severity.length ? { severity: severity.join(',') } : {}),
      ...(source ? { source } : {}),
      ...(groupId ? { group_id: groupId } : {}),
      ...(q ? { q } : {}),
    }
    if (tab === 'suppressed') p.state = 'suppressed'
    if (tab === 'active') {
      if (lifecycle) p.lifecycle = lifecycle
      if (assigned) p.assigned = assigned
      if (overdue) p.overdue = true
      if (category) p.category = category
    }
    if (tab === 'history') {
      Object.assign(p, { limit: PAGE, offset: page * PAGE })
      if (from) p.start = asIst(from)
      if (to) p.end = asIst(to)
    }
    return p
  }, [severity, source, groupId, q, tab, page, from, to, lifecycle, assigned, overdue, category])
  const reqKey = `${tab}|${JSON.stringify(params)}|${reload}`

  useEffect(() => {
    if (!listTab) return undefined
    let cancelled = false
    const url = tab === 'history' ? '/alerts/all' : '/alerts/active'
    api.get(url, { params })
      .then((r) => {
        if (cancelled) return
        const total = Number(r.headers?.['x-total-count'] ?? r.data.length)
        setResult({ key: reqKey, rows: r.data, total, error: null })
      })
      .catch((e) => { if (!cancelled) setResult({ key: reqKey, rows: [], total: 0, error: friendlyError(e) }) })
    return () => { cancelled = true }
  }, [listTab, tab, params, reqKey])

  useEffect(() => {
    let cancelled = false
    api.get('/alerts/counts', { params: groupId ? { group_id: groupId } : {} })
      .then((r) => { if (!cancelled) setCounts(r.data) })
      .catch(() => {})
    return () => { cancelled = true }
  }, [groupId, reload])

  const refresh = useCallback(() => setReload((n) => n + 1), [])
  const loading = listTab && result.key !== reqKey
  const rows = result.key === reqKey ? result.rows : []

  const onAction = async (kind, a) => {
    if (kind === 'delete' || kind === 'clear') {
      setConfirm({
        kind, alert: a,
        title: kind === 'delete' ? 'Delete alarm' : 'Clear alarm',
        message: kind === 'delete'
          ? 'This alarm will be removed from the history permanently.'
          : 'The alarm closes now. If its condition still holds, it is raised again on its next change.',
        confirmLabel: kind === 'delete' ? 'Delete' : 'Clear alarm',
      })
      return
    }
    if (kind === 'assign' || kind === 'impact' || kind === 'note') { setDialog({ kind, alert: a }); return }
    try {
      if (kind === 'take') await api.post(`/alerts/${a.id}/take`)
      if (kind === 'ack') await api.post(`/alerts/${a.id}/acknowledge`)
      if (kind === 'unack') await api.post(`/alerts/${a.id}/unacknowledge`)
      if (kind === 'unsuppress') await api.post(`/alerts/${a.id}/unsuppress`)
      toast.success({ take: 'Alarm taken — it is assigned to you', ack: 'Alarm acknowledged — it is yours', unack: 'Acknowledgement removed', unsuppress: 'Alarm is active again' }[kind])
      refresh()
    } catch (err) {
      toast.error('That did not work', friendlyError(err))
    }
  }

  const runConfirm = async () => {
    setBusy(true)
    try {
      if (confirm.kind === 'delete') await api.delete(`/alerts/${confirm.alert.id}`)
      else await api.post(`/alerts/${confirm.alert.id}/clear`)
      toast.success(confirm.kind === 'delete' ? 'Alarm deleted' : 'Alarm cleared')
      setConfirm(null)
      refresh()
    } catch (err) {
      toast.error('That did not work', friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  const exportCsv = () => downloadCsv(`alarms-${new Date().toISOString().slice(0, 10)}.csv`, [
    { label: 'ID', value: (a) => a.id },
    { label: 'Severity', value: (a) => a.severity },
    { label: 'Source', value: (a) => a.source },
    { label: 'Device', value: (a) => a.device_label },
    { label: 'IP', value: (a) => a.ip_address },
    { label: 'Message', value: (a) => a.message },
    { label: 'Count', value: (a) => a.count },
    { label: 'First seen', value: (a) => a.first_seen_at || a.triggered_at },
    { label: 'Last seen', value: (a) => a.last_seen_at },
    { label: 'Cleared', value: (a) => a.resolved_at },
    { label: 'State', value: (a) => a.state },
    { label: 'Cleared reason', value: (a) => a.cleared_reason },
    { label: 'Clear message', value: (a) => a.clear_message },
    { label: 'Suppressed by', value: (a) => a.suppressed_by },
    { label: 'Suppression reason', value: (a) => suppressedText(a) },
    { label: 'Acknowledged by', value: (a) => a.acknowledged_by_name },
    { label: 'Category', value: (a) => a.category },
    { label: 'Impact', value: (a) => a.impact },
    { label: 'Lifecycle', value: (a) => a.lifecycle },
    { label: 'Team', value: (a) => a.team_name },
    { label: 'Assignee', value: (a) => a.assignee_name },
    { label: 'Due', value: (a) => a.due_at },
    { label: 'Overdue since', value: (a) => a.overdue_at },
  ], rows)

  const items = [
    { key: 'active', label: 'Active', icon: Bell, count: counts?.active },
    { key: 'history', label: 'History', icon: History },
    { key: 'events', label: 'Events', icon: Inbox },
  ]
  const pages = Math.max(1, Math.ceil(result.total / PAGE))

  return (
    <>
      <div className="anim-fade-up">
        <PageHeader
          title="Alert centre"
          subtitle="One row per problem: repeats are counted, side-effects folded under their cause, noise held back with a reason"
          actions={isAdmin ? <Button icon={Gauge} onClick={() => navigate('/thresholds')}>Thresholds</Button> : null}
        />

        <Tabs ariaLabel="Alert views" value={tab === 'suppressed' ? 'active' : tab} onChange={(t) => { setTab(t); setPage(0) }} className="mb-4" items={items} />

        {counts && tab === 'active' && (
          <div className="flex flex-wrap items-center gap-2 mb-3">
            {SEVERITY_ORDER.map((s) => (
              <span key={s} className="inline-flex items-center gap-1.5">
                <SeverityBadge severity={s} /><span className="ui-num text-[12.5px]">{counts.by_severity?.[s] ?? 0}</span>
              </span>
            ))}
            {counts.acknowledged > 0 && <span className="ui-meta">· {counts.acknowledged} acknowledged</span>}
            {counts.suppressed > 0 && (
              <button type="button" className="ui-meta" style={{ background: 'none', border: 0, cursor: 'pointer', textDecoration: 'underline' }}
                      onClick={() => setTab('suppressed')}>
                +{counts.suppressed} suppressed
              </button>
            )}
          </div>
        )}

        {listTab && (
          <>
            <TableToolbar>
              {(tab === 'active' || tab === 'suppressed') && (
                <SegmentedControl ariaLabel="Open or suppressed" value={tab} onChange={(t) => { setTab(t); setPage(0) }} items={[
                  { key: 'active', label: 'Open', icon: Bell, count: counts?.active },
                  { key: 'suppressed', label: 'Suppressed', icon: BellOff, count: counts?.suppressed },
                ]} />
              )}
              <SearchInput value={search} onChange={setSearch} placeholder="Search messages…"
                           className="flex-1 min-w-[200px] max-w-sm" />
              <SeverityChips value={severity} onChange={(v) => { setSeverity(v); setPage(0) }} />
              <select className="ui-select" style={{ width: 150 }} value={source} aria-label="Source"
                      onChange={(e) => { setSource(e.target.value); setPage(0) }}>
                <option value="">All sources</option>
                {SOURCES.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
              </select>
              <GroupSelect groups={groups} value={group} onChange={(v) => { setGroup(v); setPage(0) }}
                           hideWhenEmpty branches={false} />
              {tab === 'active' && (
                <>
                  <select className="ui-select" style={{ width: 140 }} value={lifecycle} aria-label="Lifecycle"
                          onChange={(e) => setLifecycle(e.target.value)}>
                    <option value="">Any state</option>
                    <option value="new">New</option>
                    <option value="acknowledged">Acknowledged</option>
                    <option value="assigned">Assigned</option>
                  </select>
                  <select className="ui-select" style={{ width: 140 }} value={assigned} aria-label="Assignee"
                          onChange={(e) => setAssigned(e.target.value)}>
                    <option value="">Anyone</option>
                    <option value="me">Mine</option>
                    <option value="unassigned">Unassigned</option>
                  </select>
                  <select className="ui-select" style={{ width: 150 }} value={category} aria-label="Category"
                          onChange={(e) => setCategory(e.target.value)}>
                    <option value="">Any category</option>
                    {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
                  </select>
                  <label className="inline-flex items-center gap-1.5 text-[12.5px]">
                    <input type="checkbox" checked={overdue} onChange={(e) => setOverdue(e.target.checked)} /> Overdue
                  </label>
                </>
              )}
              {tab === 'history' && (
                <>
                  <input className="ui-input" style={{ width: 190 }} type="datetime-local" value={from}
                         aria-label="From (IST)" title="From (IST)" onChange={(e) => { setFrom(e.target.value); setPage(0) }} />
                  <input className="ui-input" style={{ width: 190 }} type="datetime-local" value={to}
                         aria-label="To (IST)" title="To (IST)" onChange={(e) => { setTo(e.target.value); setPage(0) }} />
                  <Button size="sm" icon={Download} onClick={exportCsv} disabled={!rows.length}>CSV</Button>
                </>
              )}
            </TableToolbar>
            <TableContainer attached maxHeight="calc(100vh - 360px)">
              {loading ? <TableSkeleton rows={7} columns={6} />
                : result.error ? <ErrorState title="Unable to load alarms" description={result.error} onRetry={refresh} />
                  : tab === 'history' ? <HistoryTable rows={rows} />
                    : (
                      <OpenAlarmTable
                        rows={rows} suppressed={tab === 'suppressed'} canChange={canChange} isAdmin={isAdmin}
                        onAction={onAction} version={reload} userId={user?.id}
                        emptyHint={tab === 'suppressed'
                          ? 'Alarms hidden by a rule, a parent outage, a flood or a maintenance window appear here, with the reason.'
                          : 'Every monitored object is within its thresholds.'}
                      />
                    )}
              <TableFooter
                left={loading ? 'Loading…' : tab === 'history'
                  ? `${result.total.toLocaleString()} alarm${result.total === 1 ? '' : 's'} · page ${page + 1} of ${pages}`
                  : `${rows.length} open alarm${rows.length === 1 ? '' : 's'}`}
                right={tab === 'history' && pages > 1 ? (
                  <span className="inline-flex gap-1">
                    <Button size="sm" variant="ghost" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>Previous</Button>
                    <Button size="sm" variant="ghost" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>Next</Button>
                  </span>
                ) : null}
              />
            </TableContainer>
          </>
        )}

        {tab === 'events' && <EventsTab />}
      </div>

      {dialog && <WorkflowDialog kind={dialog.kind} alert={dialog.alert} onClose={() => setDialog(null)} onDone={refresh} />}
      <ConfirmDialog
        open={Boolean(confirm)}
        onClose={() => setConfirm(null)}
        onConfirm={runConfirm}
        loading={busy}
        icon={confirm?.kind === 'delete' ? Trash2 : XCircle}
        tone={confirm?.kind === 'delete' ? 'danger' : 'primary'}
        title={confirm?.title}
        confirmLabel={confirm?.confirmLabel}
        message={confirm?.message}
      />
    </>
  )
}

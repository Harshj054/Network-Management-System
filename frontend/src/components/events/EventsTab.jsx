import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronDown, ChevronRight, Inbox } from 'lucide-react'
import api from '../../api'
import { useRealtime } from '../../context/RealtimeContext'
import { fmtIst } from '../polling/polling'
import {
  Button, EmptyState, ErrorState, SearchInput, SeverityBadge, TableContainer, TableFooter, TableSkeleton,
  TableToolbar, Tag, friendlyError,
} from '../ui'
import { CATEGORIES } from '../rules/constants'

/* Third-party event history (Task 4.3): kept apart from active alarms. */

const PAGE = 100
const ACTION_TONE = { alarm: 'danger', cleared: 'success', stored: 'neutral', dropped: 'neutral' }
const CAT_LABEL = { performance: 'Performance', capacity: 'Capacity', availability: 'Availability',
  security: 'Information security', configuration: 'Configuration', information: 'Information', other: 'Other' }

export default function EventsTab() {
  const { eventVersion } = useRealtime() || {}
  const [summary, setSummary] = useState(null)
  const [sources, setSources] = useState([])
  const [category, setCategory] = useState('')
  const [severity, setSeverity] = useState('')
  const [action, setAction] = useState('')
  const [source, setSource] = useState('')
  const [search, setSearch] = useState('')
  const [q, setQ] = useState('')
  const [page, setPage] = useState(0)
  const [data, setData] = useState({ rows: null, total: 0, error: null })
  const [open, setOpen] = useState(null)
  const [reload, setReload] = useState(0)

  useEffect(() => { const t = setTimeout(() => { setQ(search.trim()); setPage(0) }, 300); return () => clearTimeout(t) }, [search])
  useEffect(() => { api.get('/events/sources').then((r) => setSources(r.data || [])).catch(() => {}) }, [])
  const last = useRef(eventVersion)
  useEffect(() => {
    if (eventVersion === last.current) return undefined
    const t = setTimeout(() => { last.current = eventVersion; setReload((n) => n + 1) }, 1000)
    return () => clearTimeout(t)
  }, [eventVersion])

  const load = useCallback(() => {
    const params = { limit: PAGE, offset: page * PAGE, ...(category ? { category } : {}), ...(severity ? { severity } : {}),
      ...(action ? { action } : {}), ...(source ? { source_id: source } : {}), ...(q ? { q } : {}) }
    api.get('/events', { params })
      .then((r) => setData({ rows: r.data, total: Number(r.headers?.['x-total-count'] ?? r.data.length), error: null }))
      .catch((e) => setData({ rows: [], total: 0, error: friendlyError(e) }))
    api.get('/events/summary').then((r) => setSummary(r.data)).catch(() => {})
  }, [category, severity, action, source, q, page])
  useEffect(() => { load() }, [load, reload])

  const pages = Math.max(1, Math.ceil(data.total / PAGE))
  const chip = (key, label, count) => {
    const on = category === key
    return (
      <button key={key || 'all'} type="button" className="ui-badge" aria-pressed={on}
              onClick={() => { setCategory(key); setPage(0) }}
              style={{ cursor: 'pointer', border: `1px solid ${on ? 'var(--accent)' : 'var(--border)'}`,
                       background: on ? 'var(--accent-dim)' : 'transparent', color: on ? 'var(--accent-text)' : 'var(--text-secondary)' }}>
        {label}{count != null ? ` · ${count}` : ''}
      </button>
    )
  }

  return (
    <>
      <div className="flex flex-wrap gap-1.5 mb-3" role="group" aria-label="Category">
        {chip('', 'All', summary?.total)}
        {CATEGORIES.map((c) => chip(c, CAT_LABEL[c], summary?.categories?.[c] ?? 0))}
        <span className="ui-meta ml-2 self-center">counts for the last 24 h</span>
      </div>
      <TableToolbar>
        <SearchInput value={search} onChange={setSearch} placeholder="Search events…" className="flex-1 min-w-[200px] max-w-sm" />
        <select className="ui-select" style={{ width: 130 }} value={severity} aria-label="Severity"
                onChange={(e) => { setSeverity(e.target.value); setPage(0) }}>
          <option value="">Any severity</option>
          {['critical', 'major', 'minor', 'warning', 'info'].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select className="ui-select" style={{ width: 130 }} value={action} aria-label="Outcome"
                onChange={(e) => { setAction(e.target.value); setPage(0) }}>
          <option value="">Any outcome</option>
          <option value="alarm">Raised alarm</option>
          <option value="cleared">Cleared alarm</option>
          <option value="stored">Recorded only</option>
        </select>
        <select className="ui-select" style={{ width: 160 }} value={source} aria-label="Source"
                onChange={(e) => { setSource(e.target.value); setPage(0) }}>
          <option value="">All sources</option>
          {sources.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
      </TableToolbar>
      <TableContainer attached maxHeight="calc(100vh - 400px)">
        {data.error ? <ErrorState description={data.error} onRetry={load} /> : !data.rows ? <TableSkeleton rows={6} columns={6} /> : (
          <table className="ui-table">
            <thead><tr>
              <th style={{ width: 28 }} aria-label="Expand" /><th style={{ width: 100 }}>Severity</th><th>Category</th>
              <th>Source</th><th>Device / host</th><th>Message</th><th>Outcome</th><th style={{ width: 170 }}>Received (IST)</th>
            </tr></thead>
            <tbody>
              {data.rows.length === 0 ? (
                <tr><td colSpan={8} style={{ height: 'auto' }}>
                  <EmptyState icon={Inbox} title="No events" description="Events from third-party tools and polled APIs appear here." />
                </td></tr>
              ) : data.rows.map((e) => (
                <Fragment key={e.id}>
                  <tr>
                    <td>
                      <button type="button" onClick={() => setOpen(open === e.id ? null : e.id)} aria-expanded={open === e.id}
                              aria-label="Show payload" style={{ background: 'none', border: 0, cursor: 'pointer', color: 'var(--text-secondary)' }}>
                        {open === e.id ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                      </button>
                    </td>
                    <td>{e.severity === 'info' ? <Tag>info</Tag> : <SeverityBadge severity={e.severity} />}
                      {e.raw_severity && <span className="ui-meta block">{e.raw_severity}</span>}</td>
                    <td><Tag tone="accent">{CAT_LABEL[e.category] || e.category}</Tag></td>
                    <td className="text-[12px]">{e.source_name}</td>
                    <td className="text-[12px]">
                      {e.device_id ? <Link to={`/inventory/${e.device_id}`}>{e.device_label || `#${e.device_id}`}</Link> : (e.host || '—')}
                    </td>
                    <td className="ui-cell-primary" style={{ maxWidth: 420 }}>
                      <span className="truncate block" title={e.message}>{e.message}</span>
                      {e.status === 'resolved' && <span className="ui-meta">resolved</span>}
                    </td>
                    <td><Tag tone={ACTION_TONE[e.action]}>{e.action}</Tag></td>
                    <td className="ui-num text-[12px]">{fmtIst(e.received_at)}
                      {e.occurred_at && <span className="ui-meta block">occurred {fmtIst(e.occurred_at)}</span>}</td>
                  </tr>
                  {open === e.id && (
                    <tr><td colSpan={8} style={{ background: 'var(--bg-hover)', height: 'auto', padding: '8px 16px 10px 40px' }}>
                      <div className="flex gap-4 text-[12px] mb-2 flex-wrap">
                        {e.external_id && <span>External id: <code>{e.external_id}</code></span>}
                        {e.classification_rule_id && <span>Classified by rule #{e.classification_rule_id}</span>}
                        {e.alert_id && <span>Alarm #{e.alert_id} (see the Active or History tab)</span>}
                      </div>
                      <pre className="ui-cell-mono text-[11.5px]" style={{ maxHeight: 260, overflow: 'auto', margin: 0, whiteSpace: 'pre-wrap' }}>
                        {JSON.stringify(e.payload, null, 2)}
                      </pre>
                    </td></tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        )}
        <TableFooter left={`${data.total.toLocaleString()} event${data.total === 1 ? '' : 's'} · page ${page + 1} of ${pages}`}
                     right={pages > 1 ? (
                       <span className="inline-flex gap-1">
                         <Button size="sm" variant="ghost" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>Previous</Button>
                         <Button size="sm" variant="ghost" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>Next</Button>
                       </span>
                     ) : null} />
      </TableContainer>
    </>
  )
}

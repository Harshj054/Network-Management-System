import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Pencil, Play, Plus, Trash2, Workflow, X } from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import { useRealtime } from '../context/RealtimeContext'
import { fmtIst } from '../components/polling/polling'
import RuleEditor from '../components/rules/RuleEditor'
import LegacyAlertRules from '../components/rules/LegacyAlertRules'
import {
  ActionMenu, Button, Card, CardHeader, ConfirmDialog, EmptyState, ErrorState, IconButton, PageHeader,
  SeverityBadge, TableContainer, TableFooter, TableSkeleton, TableToolbar, Tag, friendlyError, useToast,
} from '../components/ui'

/* Rule engine (Task 4.1, RFP #12 a–g). */

function History({ h, m }) {
  const cells = h.padStart(m, ' ').split('')
  return (
    <span className="inline-flex gap-0.5" aria-label={`history ${h}`}>
      {cells.map((c, i) => (
        <span key={i} title={c === '1' ? 'breach' : c === '0' ? 'ok' : 'no evaluation'}
              style={{ width: 10, height: 10, borderRadius: 2, display: 'inline-block',
                       background: c === '1' ? 'var(--danger)' : c === '0' ? 'var(--success)' : 'var(--border)' }} />
      ))}
    </span>
  )
}

function StatePanel({ rule, onClose, version }) {
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const load = useCallback(() => {
    api.get(`/rules/${rule.id}/state`).then((r) => { setRows(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [rule.id])
  useEffect(() => { load() }, [load, version])
  return (
    <Card className="p-5 mt-4">
      <CardHeader title={`${rule.name} — objects (fires at ${rule.repeat_n} of the last ${rule.repeat_m})`}
                  action={<IconButton icon={X} label="Close" onClick={onClose} />} />
      <TableContainer attached maxHeight="50vh">
        {error ? <ErrorState description={error} onRetry={load} /> : !rows ? <TableSkeleton rows={4} columns={5} /> : (
          <table className="ui-table">
            <thead><tr><th>Device</th><th>Object</th><th>Last value</th><th>Last {rule.repeat_m}</th><th>State</th><th>Updated (IST)</th></tr></thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={6} style={{ height: 'auto' }}>
                  <EmptyState icon={Workflow} title="Not evaluated yet" description="Objects appear after the first evaluation." />
                </td></tr>
              ) : rows.map((s) => (
                <tr key={s.object_key}>
                  <td className="ui-cell-primary">
                    {s.device_id ? <Link to={`/inventory/${s.device_id}`}>{s.device_label || `#${s.device_id}`}</Link> : 'Combined'}
                  </td>
                  <td className="ui-cell-mono text-[12px]">{Object.values(s.labels || {}).join(' / ') || '—'}</td>
                  <td className="ui-num text-[12px]">{s.value == null ? '—' : Number(s.value).toFixed(2)}</td>
                  <td><History h={s.history} m={rule.repeat_m} /></td>
                  <td>{s.firing ? <Tag tone="danger">Firing</Tag> : <Tag tone="success">OK</Tag>}</td>
                  <td className="ui-num text-[12px]">{fmtIst(s.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </TableContainer>
    </Card>
  )
}

/* The Rules tab of Thresholds & rules (formerly its own page, /rules). */
export default function Rules({ embedded = false }) {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin' && !user?.restricted
  const { ruleVersion } = useRealtime() || {}
  const toast = useToast()
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const [catalog, setCatalog] = useState(null)
  const [editing, setEditing] = useState(null)
  const [selected, setSelected] = useState(null)
  const [confirm, setConfirm] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    api.get('/rules').then((r) => { setRows(r.data); setError(null) }).catch((e) => setError(friendlyError(e)))
  }, [])
  useEffect(() => { load() }, [load, ruleVersion])
  useEffect(() => { api.get('/rules/catalog').then((r) => setCatalog(r.data)).catch(() => {}) }, [])

  const evaluate = async (r) => {
    try {
      const res = await api.post(`/rules/${r.id}/evaluate`)
      toast.success('Rule evaluated', `${res.data.raised} raised, ${res.data.cleared} cleared${res.data.failed ? `, ${res.data.failed} failed` : ''}.`)
      load()
    } catch (err) { toast.error('Evaluation failed', friendlyError(err)) }
  }
  const remove = async () => {
    setBusy(true)
    try {
      await api.delete(`/rules/${confirm.id}`)
      toast.success('Rule deleted', 'Its open alarms were cleared.')
      if (selected?.id === confirm.id) setSelected(null)
      setConfirm(null)
      load()
    } catch (err) { toast.error('Unable to delete the rule', friendlyError(err)) } finally { setBusy(false) }
  }

  return (
    <div className="anim-fade-up">
      {!embedded && <PageHeader title="Rules"
                  subtitle="Scoped rules over metric windows or alarm state, with N-of-M repeat counters and their own messages" />}
      <TableToolbar>
        <span className="ui-meta">Severity mapping: error → Major, warning → Warning, information → Info (shown here, never an alarm).</span>
        {isAdmin && <Button className="ml-auto" variant="primary" icon={Plus} onClick={() => setEditing('new')}>New rule</Button>}
      </TableToolbar>
      <TableContainer attached>
        {error ? <ErrorState description={error} onRetry={load} /> : !rows ? <TableSkeleton rows={4} columns={6} /> : (
          <table className="ui-table">
            <thead>
              <tr>
                <th>Rule</th><th>Applies to</th><th>Condition</th><th style={{ width: 110 }}>Severity</th>
                <th style={{ width: 80 }}>Repeat</th><th style={{ width: 80 }}>Firing</th><th>Last run (IST)</th>
                {isAdmin && <th className="ui-cell-actions">Actions</th>}
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={8} style={{ height: 'auto' }}>
                  <EmptyState icon={Workflow} title="No rules yet"
                              description={isAdmin ? 'Add one: a scope, a condition and how often it must hold.' : 'An administrator has not defined any rule.'} />
                </td></tr>
              ) : rows.map((r) => (
                <tr key={r.id} onClick={() => setSelected(r)} style={{ cursor: 'pointer', opacity: r.enabled ? 1 : 0.6 }}
                    aria-selected={selected?.id === r.id}>
                  <td className="ui-cell-primary">{r.name}
                    <span className="ui-meta block">{r.description || ''}{!r.enabled && ' · disabled'}{r.device_filter?.length ? ` · ${r.device_filter.length} filter(s)` : ''}</span>
                  </td>
                  <td className="text-[12px]">{r.scope_label}</td>
                  <td className="text-[12px] ui-cell-mono">{r.condition_text}</td>
                  <td>{r.severity === 'info' ? <Tag>info</Tag> : <SeverityBadge severity={r.mapped_severity} />}
                    <span className="ui-meta block">{r.severity}</span></td>
                  <td className="ui-num text-[12px]">{r.repeat_n} of {r.repeat_m}</td>
                  <td>{r.firing ? <Tag tone="danger">{r.firing}</Tag> : <span className="ui-meta">0</span>}</td>
                  <td className="text-[12px]">{r.last_run_at ? fmtIst(r.last_run_at) : '—'}
                    <span className="ui-meta block" style={{ color: r.last_run_status?.startsWith('error') ? 'var(--danger)' : undefined }}>
                      {r.last_run_status || ''}
                    </span>
                  </td>
                  {isAdmin && (
                    <td className="ui-cell-actions" onClick={(e) => e.stopPropagation()}>
                      <ActionMenu label={`Actions for ${r.name}`} items={[
                        { label: 'Edit', icon: Pencil, onSelect: () => setEditing(r) },
                        { label: 'Evaluate now', icon: Play, onSelect: () => evaluate(r) },
                        { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setConfirm(r) },
                      ]} />
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {rows && <TableFooter left={`${rows.length} rule${rows.length === 1 ? '' : 's'}`} />}
      </TableContainer>
      {selected && <StatePanel key={selected.id} rule={selected} onClose={() => setSelected(null)} version={ruleVersion} />}
      {editing && <RuleEditor rule={editing === 'new' ? null : editing} catalog={catalog}
                              onClose={() => setEditing(null)} onSaved={load} />}
      <ConfirmDialog open={Boolean(confirm)} onClose={() => setConfirm(null)} onConfirm={remove} loading={busy}
                     title={`Delete “${confirm?.name}”?`} confirmLabel="Delete"
                     message="Alarms this rule holds open are cleared, and its counts are forgotten." />
      {/* Formerly the Alerts page's "Rules" tab. Opened by /rules#legacy-rules. */}
      {/* Same audience as before (the Alerts page): the API serves them to admins and operators. */}
      {['admin', 'operator'].includes(user?.role) && (
        <details id="legacy-rules" className="mt-6" open={window.location.hash === '#legacy-rules'}>
          <summary className="ui-section-title cursor-pointer mb-3" style={{ fontSize: 14 }}>Legacy alert rules (read only)</summary>
          <LegacyAlertRules />
        </details>
      )}
    </div>
  )
}

import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Pencil, Plus, RefreshCw, Sigma, Trash2, X } from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import { useRealtime } from '../context/RealtimeContext'
import { fmtIst } from '../components/polling/polling'
import BaselineEditor from '../components/baselines/BaselineEditor'
import {
  ActionMenu, Button, Card, CardHeader, ConfirmDialog, EmptyState, ErrorState, IconButton, PageHeader,
  SeverityBadge, TableContainer, TableFooter, TableSkeleton, TableToolbar, Tag, friendlyError, useToast,
} from '../components/ui'

/* Dynamic (sigma) thresholds (Task 4.2, RFP #7). */

const n2 = (v) => (v == null ? '—' : Number(v).toFixed(2))
const VERDICT = { set: { tone: 'danger', label: 'Outside' }, hold: { tone: 'success', label: 'Inside' }, reset: { tone: 'success', label: 'Inside' } }

function Series({ profile, onClose, isAdmin, onChanged }) {
  const toast = useToast()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const load = useCallback(() => {
    api.get(`/baselines/${profile.id}/series`).then((r) => { setData(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [profile.id])
  useEffect(() => { load() }, [load])
  const recompute = async () => {
    setBusy(true)
    try {
      const r = await api.post(`/baselines/${profile.id}/recompute`)
      toast.success('Baselines rebuilt', `${r.data.series} series · ${r.data.raised} raised, ${r.data.cleared} cleared.`)
      load(); onChanged?.()
    } catch (err) { toast.error('Recompute failed', friendlyError(err)) } finally { setBusy(false) }
  }
  return (
    <Card className="p-5 mt-4">
      <CardHeader title={`${profile.name} — series now${data ? ` (${data.slot})` : ''}`}
                  action={<span className="inline-flex gap-1">
                    {isAdmin && <Button size="sm" icon={RefreshCw} loading={busy} onClick={recompute}>Recompute</Button>}
                    <IconButton icon={X} label="Close" onClick={onClose} />
                  </span>} />
      <TableContainer attached maxHeight="55vh">
        {error ? <ErrorState description={error} onRetry={load} /> : !data ? <TableSkeleton rows={5} columns={6} /> : (
          <table className="ui-table">
            <thead><tr><th>Device</th><th>Object</th><th>Value</th><th>Mean</th><th>σ</th><th>z</th><th>Now</th></tr></thead>
            <tbody>
              {data.series.length === 0 ? (
                <tr><td colSpan={7} style={{ height: 'auto' }}>
                  <EmptyState icon={Sigma} title="No series with a baseline and a current value"
                              description="Baselines need enough history in the current slot; recompute after changing the profile." />
                </td></tr>
              ) : data.series.map((s, i) => (
                <tr key={i}>
                  <td className="ui-cell-primary"><Link to={`/inventory/${s.device_id}`}>{s.device || `#${s.device_id}`}</Link></td>
                  <td className="ui-cell-mono text-[12px]">{Object.values(s.labels || {}).join(' / ') || '—'}</td>
                  <td className="ui-num">{n2(s.value)}</td>
                  <td className="ui-num">{n2(s.mean)}</td>
                  <td className="ui-num">{n2(s.stddev)}</td>
                  <td className="ui-num" style={{ color: Math.abs(s.z) >= profile.sigma_set ? 'var(--danger)' : undefined }}>
                    {s.z >= 0 ? '+' : ''}{Number(s.z).toFixed(1)}
                  </td>
                  <td><Tag tone={VERDICT[s.verdict]?.tone}>{VERDICT[s.verdict]?.label || s.verdict}</Tag></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {data && <TableFooter left={`${data.series.length} series shown, most unusual first`} />}
      </TableContainer>
    </Card>
  )
}

/* The Dynamic (sigma) tab of Thresholds & rules (formerly its own page, /baselines). */
export default function Baselines({ embedded = false }) {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin' && !user?.restricted
  const { ruleVersion } = useRealtime() || {}
  const toast = useToast()
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const [metrics, setMetrics] = useState([])
  const [editing, setEditing] = useState(null)
  const [selected, setSelected] = useState(null)
  const [confirm, setConfirm] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    api.get('/baselines').then((r) => { setRows(r.data); setError(null) }).catch((e) => setError(friendlyError(e)))
  }, [])
  useEffect(() => { load() }, [load, ruleVersion])
  useEffect(() => { api.get('/rules/catalog').then((r) => setMetrics(r.data?.metrics || [])).catch(() => {}) }, [])

  const remove = async () => {
    setBusy(true)
    try {
      await api.delete(`/baselines/${confirm.id}`)
      toast.success('Profile deleted', 'Its baselines and open alarms are gone.')
      if (selected?.id === confirm.id) setSelected(null)
      setConfirm(null); load()
    } catch (err) { toast.error('Unable to delete', friendlyError(err)) } finally { setBusy(false) }
  }

  return (
    <div className="anim-fade-up">
      {!embedded && <PageHeader title="Dynamic thresholds"
                  subtitle="Statistical (sigma) thresholds: each series against its own usual range, by hour of the week or rolling" />}
      <TableToolbar>
        <span className="ui-meta">Bands are drawn on a device's CPU and memory charts when a profile covers them.</span>
        {isAdmin && <Button className="ml-auto" variant="primary" icon={Plus} onClick={() => setEditing('new')}>New profile</Button>}
      </TableToolbar>
      <TableContainer attached>
        {error ? <ErrorState description={error} onRetry={load} /> : !rows ? <TableSkeleton rows={4} columns={6} /> : (
          <table className="ui-table">
            <thead><tr>
              <th>Profile</th><th>Metric</th><th>Applies to</th><th>Baseline</th><th>Set / reset</th>
              <th>Severity</th><th>Series</th><th>Firing</th><th>Evaluated (IST)</th>
              {isAdmin && <th className="ui-cell-actions">Actions</th>}
            </tr></thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={10} style={{ height: 'auto' }}>
                  <EmptyState icon={Sigma} title="No dynamic thresholds yet"
                              description={isAdmin ? 'Add a profile for a metric whose normal level changes through the day or week.' : 'An administrator has not defined any.'} />
                </td></tr>
              ) : rows.map((p) => (
                <tr key={p.id} onClick={() => setSelected(p)} style={{ cursor: 'pointer', opacity: p.enabled ? 1 : 0.6 }}>
                  <td className="ui-cell-primary">{p.name}<span className="ui-meta block">{p.description || ''}{!p.enabled && ' · disabled'}</span></td>
                  <td className="ui-cell-mono text-[12px]">{p.metric_name}{p.target_pattern ? ` [${p.target_pattern}]` : ''}</td>
                  <td className="text-[12px]">{p.scope_label}</td>
                  <td className="text-[12px]">{p.method === 'hour_of_week' ? 'Hour of week' : 'Rolling'} · {p.resolution} · {p.lookback_days} d
                    <span className="ui-meta block">every {Math.round(p.evaluate_every_s / 60)} min</span></td>
                  <td className="text-[12px]">{p.polarity === 'rising' ? '↑' : p.polarity === 'falling' ? '↓' : '↕'} {p.sigma_set}σ / {p.sigma_reset}σ</td>
                  <td><SeverityBadge severity={p.severity} /></td>
                  <td className="ui-num">{p.series}</td>
                  <td>{p.firing ? <Tag tone="danger">{p.firing}</Tag> : <span className="ui-meta">0</span>}</td>
                  <td className="text-[12px]">{p.last_evaluated_at ? fmtIst(p.last_evaluated_at) : '—'}</td>
                  {isAdmin && (
                    <td className="ui-cell-actions" onClick={(e) => e.stopPropagation()}>
                      <ActionMenu label={`Actions for ${p.name}`} items={[
                        { label: 'Edit', icon: Pencil, onSelect: () => setEditing(p) },
                        { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setConfirm(p) },
                      ]} />
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {rows && <TableFooter left={`${rows.length} profile${rows.length === 1 ? '' : 's'}`} />}
      </TableContainer>
      {selected && <Series key={selected.id} profile={selected} isAdmin={isAdmin} onClose={() => setSelected(null)} onChanged={load} />}
      {editing && <BaselineEditor profile={editing === 'new' ? null : editing} metrics={metrics}
                                  onClose={() => setEditing(null)} onSaved={load} />}
      <ConfirmDialog open={Boolean(confirm)} onClose={() => setConfirm(null)} onConfirm={remove} loading={busy}
                     title={`Delete “${confirm?.name}”?`} confirmLabel="Delete"
                     message="Its cached baselines are deleted and the alarms it holds open are cleared." />
    </div>
  )
}

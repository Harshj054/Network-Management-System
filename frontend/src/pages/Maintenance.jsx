import { useCallback, useEffect, useMemo, useState } from 'react'
import { CalendarClock, CalendarDays, List, Pencil, Plus, Square, Trash2, Wrench } from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import { useRealtime } from '../context/RealtimeContext'
import { useMaintenance } from '../context/MaintenanceContext'
import WindowEditor from '../components/maintenance/WindowEditor'
import { SuppressionRulesSection } from './AlarmSettings'
import {
  STATE_LABEL, STATE_TONE, componentsText, effectsText, fmtMinutes, fmtSpan, istDay,
} from '../components/maintenance/maintenance'
import {
  ActionMenu, Button, ConfirmDialog, EmptyState, ErrorState, PageHeader, SearchInput, SegmentedControl,
  TableContainer, TableFooter, TableSkeleton, TableToolbar, Tag, friendlyError, useToast,
} from '../components/ui'

/* Maintenance windows (Task 3.1, RFP #20): one-off and recurring windows that
   stop polling, hold alarms back and pause the SLA clock. */

function canChange(user, w) {
  if (!user || !['admin', 'operator'].includes(user.role)) return false
  if (w.scope_type === 'device') return true
  return user.role === 'admin' && !user.restricted
}

function Windows({ user, onEdit, version }) {
  const toast = useToast()
  const { reload: reloadBadges } = useMaintenance()
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const [state, setState] = useState('')
  const [q, setQ] = useState('')
  const [confirm, setConfirm] = useState(null)   // {kind: 'delete'|'end', w}
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    api.get('/maintenance', { params: { ...(state ? { state } : {}), ...(q.trim() ? { q: q.trim() } : {}) } })
      .then((r) => { setRows(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [state, q])
  useEffect(() => { load() }, [load, version])

  const act = async () => {
    setBusy(true)
    const { kind, w } = confirm
    try {
      if (kind === 'delete') {
        await api.delete(`/maintenance/${w.id}`)
        toast.success('Maintenance window deleted', 'Past occurrences stay on record for SLA figures.')
      } else {
        await api.post(`/maintenance/${w.id}/end`)
        toast.success('Maintenance ended', 'Polling and alarms resume now; later occurrences still happen.')
      }
      setConfirm(null)
      reloadBadges()
      load()
    } catch (err) {
      toast.error(kind === 'delete' ? 'Unable to delete the window' : 'Unable to end the window', friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <TableToolbar>
        <SearchInput value={q} onChange={setQ} placeholder="Search windows…" className="flex-1 min-w-[200px] max-w-sm" />
        <SegmentedControl ariaLabel="State" value={state} onChange={setState} items={[
          { key: '', label: 'All' },
          { key: 'active', label: 'In progress' },
          { key: 'upcoming', label: 'Scheduled' },
          { key: 'ended', label: 'Ended' },
          { key: 'disabled', label: 'Disabled' },
        ]} />
      </TableToolbar>
      <TableContainer attached>
        {error ? <ErrorState description={error} onRetry={load} /> : !rows ? <TableSkeleton rows={5} columns={6} /> : (
          <table className="ui-table">
            <thead>
              <tr>
                <th scope="col">Window</th>
                <th scope="col" style={{ width: 110 }}>State</th>
                <th scope="col">Schedule</th>
                <th scope="col">Covers</th>
                <th scope="col">Now / next (IST)</th>
                <th scope="col">Effect</th>
                <th className="ui-cell-actions" scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={7} style={{ height: 'auto' }}>
                  <EmptyState icon={Wrench} title="No maintenance windows"
                              description="Schedule one before planned work, so the devices are not alarmed and their SLA is not charged." />
                </td></tr>
              ) : rows.map((w) => {
                const occ = w.current || w.next
                const editable = canChange(user, w)
                return (
                  <tr key={w.id} style={{ opacity: w.state === 'ended' || w.state === 'disabled' ? 0.7 : 1 }}>
                    <td className="ui-cell-primary">
                      {w.name}
                      {w.reason && <span className="ui-meta block truncate" title={w.reason}>{w.reason}</span>}
                    </td>
                    <td><Tag tone={STATE_TONE[w.state]}>{STATE_LABEL[w.state] || w.state}</Tag></td>
                    <td className="text-[12px]" style={{ maxWidth: 260 }}>
                      {w.schedule_text}
                      <span className="ui-meta block">{fmtMinutes(w.duration_minutes)} each</span>
                    </td>
                    <td className="text-[12px]" style={{ maxWidth: 240 }}>
                      <span className="truncate block" title={w.scope_labels.join(', ')}>
                        {w.scope_labels.slice(0, 3).join(', ')}{w.scope_labels.length > 3 ? ` +${w.scope_labels.length - 3}` : ''}
                      </span>
                      <span className="ui-meta">{w.device_count} device{w.device_count === 1 ? '' : 's'} · {componentsText(w.components)}</span>
                    </td>
                    <td className="text-[12px] ui-num">
                      {occ ? fmtSpan(occ.starts_at, occ.ends_at) : '—'}
                    </td>
                    <td className="text-[12px]">{effectsText(w)}</td>
                    <td className="ui-cell-actions">
                      {editable && (
                        <ActionMenu label={`Actions for ${w.name}`} items={[
                          { label: 'Edit', icon: Pencil, onSelect: () => onEdit(w) },
                          ...(w.state === 'active'
                            ? [{ label: 'End now', icon: Square, onSelect: () => setConfirm({ kind: 'end', w }) }] : []),
                          { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true,
                            onSelect: () => setConfirm({ kind: 'delete', w }) },
                        ]} />
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
        {rows && <TableFooter left={`${rows.length} window${rows.length === 1 ? '' : 's'}`} />}
      </TableContainer>
      <ConfirmDialog
        open={Boolean(confirm)}
        onClose={() => setConfirm(null)}
        onConfirm={act}
        loading={busy}
        tone={confirm?.kind === 'end' ? 'warning' : 'danger'}
        title={confirm?.kind === 'end' ? `End “${confirm?.w.name}” now?` : `Delete “${confirm?.w.name}”?`}
        confirmLabel={confirm?.kind === 'end' ? 'End now' : 'Delete'}
        message={confirm?.kind === 'end'
          ? 'Polling and alarms resume immediately and the SLA clock starts again. Later occurrences of this window still happen.'
          : 'A running occurrence ends now and future ones are removed. Past occurrences stay on record, so SLA figures already reported do not change.'}
      />
    </>
  )
}

function Calendar({ version }) {
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const load = useCallback(() => {
    const start = new Date().toISOString()
    const end = new Date(Date.now() + 30 * 86400_000).toISOString()
    api.get('/maintenance/occurrences', { params: { start, end } })
      .then((r) => { setRows(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [])
  useEffect(() => { load() }, [load, version])

  const days = useMemo(() => {
    const out = new Map()
    for (const o of rows || []) {
      const k = istDay(o.starts_at)
      if (!out.has(k)) out.set(k, [])
      out.get(k).push(o)
    }
    return [...out.entries()]
  }, [rows])

  if (error) return <ErrorState description={error} onRetry={load} />
  if (!rows) return <TableSkeleton rows={4} columns={3} />
  if (!rows.length) {
    return <EmptyState icon={CalendarDays} title="Nothing scheduled in the next 30 days" />
  }
  return (
    <div className="space-y-4">
      {days.map(([day, occs]) => (
        <div key={day}>
          <p className="text-[12.5px] font-semibold m-0 mb-1.5">{day}</p>
          <div className="space-y-1.5">
            {occs.map((o) => (
              <div key={o.id} className="flex items-center gap-3 rounded px-3 py-2 text-[12.5px]"
                   style={{ border: '1px solid var(--border)' }}>
                <Wrench size={13} style={{ color: 'var(--plum)' }} aria-hidden="true" />
                <span className="font-medium">{o.name}</span>
                <span className="ui-meta ui-num">{fmtSpan(o.starts_at, o.ends_at)}</span>
                <span className="ui-meta ml-auto">
                  {o.scope_type === 'all' ? 'Every device' : `${o.scope_ids?.length || 0} ${o.scope_type}${o.scope_ids?.length === 1 ? '' : 's'}`}
                  {' · '}{componentsText(o.components)}
                </span>
              </div>
            ))}
          </div>
        </div>
      ))}
    </div>
  )
}

export default function Maintenance() {
  const { user } = useAuth()
  const { maintenanceVersion } = useRealtime() || {}
  const [editing, setEditing] = useState(null)   // null | 'new' | window
  const [saved, setSaved] = useState(0)
  const canWrite = ['admin', 'operator'].includes(user?.role)
  const version = `${maintenanceVersion}-${saved}`

  return (
    <div className="anim-fade-up">
      <PageHeader
        title="Maintenance & suppression"
        subtitle="Planned work and standing rules that hold alarms back: devices in a window are not polled and their SLA clock stops"
        actions={canWrite && (
          <Button variant="primary" icon={Plus} onClick={() => setEditing('new')}>Schedule maintenance</Button>
        )}
      />
      {/* One page, three sections (formerly two tabs here plus the
          suppression rules on the Alerts page's Settings tab). */}
      <details className="mb-5" open>
        <summary className="ui-section-title cursor-pointer mb-2 inline-flex items-center gap-2" style={{ fontSize: 14 }}>
          <CalendarClock size={14} aria-hidden="true" /> Next 30 days
        </summary>
        <div style={{ maxHeight: 280, overflowY: 'auto' }}><Calendar version={version} /></div>
      </details>
      <h2 className="ui-section-title mb-2 inline-flex items-center gap-2" style={{ fontSize: 14 }}>
        <List size={14} aria-hidden="true" /> Windows
      </h2>
      <Windows user={user} onEdit={setEditing} version={version} />
      {user?.role === 'admin' && (
        <section id="suppression" className="mt-6">
          <SuppressionRulesSection />
        </section>
      )}
      {editing && (
        <WindowEditor
          window={editing === 'new' ? null : editing}
          user={user}
          onClose={() => setEditing(null)}
          onSaved={() => setSaved((n) => n + 1)}
        />
      )}
    </div>
  )
}

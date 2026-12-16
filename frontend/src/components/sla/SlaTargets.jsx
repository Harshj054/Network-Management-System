import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Pencil, Plus, Target, Trash2, X } from 'lucide-react'
import api from '../../api'
import { fmtIst } from '../polling/polling'
import {
  ActionMenu, Button, Card, CardHeader, ConfirmDialog, EmptyState, ErrorState, IconButton,
  SegmentedControl, TableContainer, TableFooter, TableSkeleton, TableToolbar, Tag, friendlyError, useToast,
} from '../ui'
import SlaEditor from './SlaEditor'
import { BudgetBar, SlaStateTag } from './SlaWidgets'
import { PERIOD_LABEL, fmtDuration, fmtPct, targetText } from './sla'

/* SLA definitions and how each one stands (Task 3.2). */

function scopeText(s) {
  return s.scope_label || s.scope_type
}

function Standings({ sla, period, onClose, version }) {
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const targets = [
    ...(sla.availability_target_pct != null ? [{ key: 'availability', label: 'Availability' }] : []),
    ...sla.targets.map((t) => ({ key: t.metric_name, label: t.metric_name })),
  ]
  const [target, setTarget] = useState(targets[0]?.key || '')
  const [state, setState] = useState('')

  const load = useCallback(() => {
    api.get(`/sla/${sla.id}/status`, { params: { period, ...(target ? { target } : {}), ...(state ? { state } : {}) } })
      .then((r) => { setRows(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [sla.id, period, target, state])
  useEffect(() => { load() }, [load, version])

  return (
    <Card className="p-5 mt-4">
      <CardHeader
        title={`${sla.name} — by device`}
        action={<IconButton icon={X} label="Close" onClick={onClose} />}
      />
      <TableToolbar>
        {targets.length > 1 && (
          <SegmentedControl ariaLabel="Target" value={target} onChange={setTarget}
                            items={targets.map((t) => ({ key: t.key, label: rows?.find((r) => r.target === t.key)?.target_label || t.label }))} />
        )}
        <SegmentedControl ariaLabel="State" value={state} onChange={setState} items={[
          { key: '', label: 'All' }, { key: 'breached', label: 'Breached' },
          { key: 'warning', label: 'At risk' }, { key: 'ok', label: 'Within' }, { key: 'no_data', label: 'No data' },
        ]} />
      </TableToolbar>
      <TableContainer attached maxHeight="60vh">
        {error ? <ErrorState description={error} onRetry={load} /> : !rows ? <TableSkeleton rows={5} columns={6} /> : (
          <table className="ui-table">
            <thead>
              <tr>
                <th scope="col">Device</th>
                <th scope="col" style={{ width: 120 }}>Standing</th>
                <th scope="col">Compliance</th>
                <th scope="col">Budget used</th>
                <th scope="col">Bad time / allowed</th>
                <th scope="col">Remaining</th>
                <th scope="col">Maintenance excluded</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={7} style={{ height: 'auto' }}>
                  <EmptyState icon={Target} title="No standings yet" description="They appear after the next evaluation (every 5 minutes)." />
                </td></tr>
              ) : rows.map((r) => (
                <tr key={`${r.device_id}-${r.target}`}>
                  <td className="ui-cell-primary">
                    <Link to={`/inventory/${r.device_id}`}>{r.device_label || r.ip_address}</Link>
                    <span className="ui-meta block ui-num">{r.ip_address}</span>
                  </td>
                  <td><SlaStateTag state={r.state} /></td>
                  <td className="ui-num">{fmtPct(r.compliance_pct)}<span className="ui-meta block">{targetText(r)}</span></td>
                  <td><BudgetBar used={r.budget_used_pct} warnAt={sla.warning_budget_pct} /></td>
                  <td className="ui-num text-[12px]">{fmtDuration(r.bad_seconds)} / {fmtDuration(r.budget_seconds)}</td>
                  <td className="ui-num text-[12px]">{fmtDuration(r.budget_remaining_seconds)}</td>
                  <td className="ui-num text-[12px]">{r.excluded_seconds ? fmtDuration(r.excluded_seconds) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {rows && <TableFooter left={`${rows.length} standing${rows.length === 1 ? '' : 's'}`}
                              right={rows[0] ? `Evaluated ${fmtIst(rows[0].evaluated_at)}` : undefined} />}
      </TableContainer>
    </Card>
  )
}

function SummaryCell({ s, warnAt }) {
  const d = s.detail || {}
  return (
    <div className="flex items-center gap-3 flex-wrap text-[12px]">
      <span className="font-medium" style={{ minWidth: 110 }}>{s.target_label}</span>
      <SlaStateTag state={s.state} />
      <span className="ui-num">{fmtPct(s.compliance_pct)}</span>
      <BudgetBar used={s.budget_used_pct} warnAt={warnAt} width={80} />
      <span className="ui-meta">
        {d.breached ? `${d.breached} breached · ` : ''}{d.warning ? `${d.warning} at risk · ` : ''}{d.devices ?? 0} devices
      </span>
    </div>
  )
}

export default function SlaTargets({ isAdmin, version }) {
  const toast = useToast()
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const [period, setPeriod] = useState('current')
  const [selected, setSelected] = useState(null)
  const [editing, setEditing] = useState(null)
  const [confirm, setConfirm] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    api.get('/sla', { params: { period } })
      .then((r) => { setRows(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [period])
  useEffect(() => { load() }, [load, version])

  const remove = async () => {
    setBusy(true)
    try {
      await api.delete(`/sla/${confirm.id}`)
      toast.success('SLA deleted', 'Its open alarms clear at the next evaluation.')
      if (selected?.id === confirm.id) setSelected(null)
      setConfirm(null)
      load()
    } catch (err) {
      toast.error('Unable to delete the SLA', friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  const current = selected && rows ? rows.find((r) => r.id === selected.id) : null

  return (
    <>
      <TableToolbar>
        <SegmentedControl ariaLabel="Period" value={period} onChange={setPeriod} items={[
          { key: 'current', label: 'This period' }, { key: 'previous', label: 'Last period' },
        ]} />
        {isAdmin && <Button className="ml-auto" variant="primary" icon={Plus} onClick={() => setEditing('new')}>New SLA</Button>}
      </TableToolbar>
      <TableContainer attached>
        {error ? <ErrorState description={error} onRetry={load} /> : !rows ? <TableSkeleton rows={4} columns={4} /> : (
          <table className="ui-table">
            <thead>
              <tr>
                <th scope="col">SLA</th>
                <th scope="col">Applies to</th>
                <th scope="col">Targets</th>
                <th scope="col">Standing ({period === 'current' ? 'so far' : 'final'})</th>
                {isAdmin && <th className="ui-cell-actions" scope="col">Actions</th>}
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={5} style={{ height: 'auto' }}>
                  <EmptyState icon={Target} title="No SLAs yet"
                              description={isAdmin ? 'Add one with an availability target, performance targets or both.' : 'An administrator has not defined any SLA.'} />
                </td></tr>
              ) : rows.map((s) => (
                <tr key={s.id} onClick={() => setSelected(s)} style={{ cursor: 'pointer', opacity: s.enabled ? 1 : 0.6 }}
                    aria-selected={selected?.id === s.id}>
                  <td className="ui-cell-primary">
                    {s.name}
                    <span className="ui-meta block">
                      {PERIOD_LABEL[s.period]} · {s.calendar === 'business'
                        ? `business hours ${String(s.business_start).slice(0, 5)}–${String(s.business_end).slice(0, 5)} IST` : '24 × 7'}
                      {!s.enabled && ' · disabled'}{!s.alarms_enabled && ' · no alarms'}
                    </span>
                  </td>
                  <td className="text-[12px]">{scopeText(s)}</td>
                  <td className="text-[12px]">
                    {s.availability_target_pct != null && <Tag tone="accent" className="mr-1">≥ {s.availability_target_pct}% up</Tag>}
                    {s.targets.map((t) => (
                      <Tag key={t.id} className="mr-1">{t.metric_name} {t.comparator} {t.target_value} ({t.required_pct}%)</Tag>
                    ))}
                  </td>
                  <td>
                    {s.summary.length === 0
                      ? <span className="ui-meta">Not evaluated yet</span>
                      : <div className="space-y-1">{s.summary.map((x) => <SummaryCell key={x.target} s={x} warnAt={s.warning_budget_pct} />)}</div>}
                  </td>
                  {isAdmin && (
                    <td className="ui-cell-actions" onClick={(e) => e.stopPropagation()}>
                      <ActionMenu label={`Actions for ${s.name}`} items={[
                        { label: 'Edit', icon: Pencil, onSelect: () => setEditing(s) },
                        { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setConfirm(s) },
                      ]} />
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {rows && <TableFooter left={`${rows.length} SLA${rows.length === 1 ? '' : 's'}`} />}
      </TableContainer>

      {current && <Standings key={`${current.id}-${period}`} sla={current} period={period} version={version}
                             onClose={() => setSelected(null)} />}

      {editing && (
        <SlaEditor sla={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={load} />
      )}
      <ConfirmDialog
        open={Boolean(confirm)} onClose={() => setConfirm(null)} onConfirm={remove} loading={busy}
        title={`Delete “${confirm?.name}”?`} confirmLabel="Delete"
        message="Its standings, including past periods, are deleted with it. Open SLA alarms clear at the next evaluation."
      />
    </>
  )
}

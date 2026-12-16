import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Cable, Pencil, Plus, Trash2, X } from 'lucide-react'
import api from '../../api'
import { fmtIst } from '../polling/polling'
import { asIst, toIstLocal } from '../maintenance/maintenance'
import {
  ActionMenu, Button, Card, CardHeader, ConfirmDialog, EmptyState, ErrorState, IconButton,
  TableContainer, TableFooter, TableSkeleton, TableToolbar, Tag, TextField, friendlyError, useToast,
} from '../ui'
import LinkGroupEditor from './LinkGroupEditor'
import { LINK_STATE, MEMBER_STATE, PERIOD_LABEL, fmtDuration, fmtPct } from './sla'

/* Primary/secondary link groups (Task 3.3): one site's circuits measured
   together (any link up) and one by one (per ISP). */

const ROLE_LABEL = { primary: 'Primary', secondary: 'Secondary', backup: 'Backup' }

function StateTag({ map, state }) {
  const m = map[state] || map.unknown
  return <Tag tone={m.tone}>{m.label}</Tag>
}

function FigureCells({ fig, target }) {
  if (!fig) return <><td>—</td><td>—</td><td>—</td><td>—</td></>
  const miss = target != null && fig.availability_pct != null && fig.availability_pct < target
  return (
    <>
      <td className="ui-num" style={{ color: miss ? 'var(--danger)' : undefined }}>
        {fmtPct(fig.availability_pct)}
        {target != null && <span className="ui-meta block">target {target}%</span>}
      </td>
      <td className="ui-num text-[12px]">{fmtDuration(fig.down_seconds)}</td>
      <td className="ui-num text-[12px]">
        {fig.outages ?? 0}
        {fig.longest_outage_seconds ? <span className="ui-meta block">longest {fmtDuration(fig.longest_outage_seconds)}</span> : null}
      </td>
      <td className="ui-num text-[12px]">
        {fig.maintenance_seconds ? fmtDuration(fig.maintenance_seconds) : '—'}
        {fig.excluded_seconds > fig.maintenance_seconds
          ? <span className="ui-meta block">{fmtDuration(fig.excluded_seconds - fig.maintenance_seconds)} unobserved</span> : null}
      </td>
    </>
  )
}

/** A group's members and outage log over a chosen IST range. */
export function LinkGroupDetail({ groupId, onClose }) {
  const [g, setG] = useState(null)
  const [error, setError] = useState(null)
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')

  const load = useCallback(() => {
    const params = {}
    if (start) params.start = asIst(start)
    if (end) params.end = asIst(end)
    api.get(`/link-groups/${groupId}`, { params })
      .then((r) => {
        setG(r.data); setError(null)
        const pf = r.data.period_figures
        if (pf && !start && !end) { setStart(toIstLocal(pf.start)); setEnd(toIstLocal(pf.end)) }
      })
      .catch((e) => setError(friendlyError(e)))
  }, [groupId, start, end])
  useEffect(() => { load() }, [groupId])  // eslint-disable-line react-hooks/exhaustive-deps

  const pf = g?.period_figures
  const combined = pf?.combined
  const log = []
  if (pf && g) {
    for (const m of g.members) {
      for (const o of pf.members?.[String(m.id)]?.outage_log || []) log.push({ ...o, m })
    }
    for (const o of combined?.outage_log || []) log.push({ ...o, m: null })
    log.sort((a, b) => (a.from < b.from ? 1 : -1))
  }

  return (
    <Card className="p-5 mt-4">
      <CardHeader
        title={g ? `${g.name}${g.site ? ` — ${g.site}` : ''}` : 'Link group'}
        action={onClose && <IconButton icon={X} label="Close" onClick={onClose} />}
      />
      <TableToolbar>
        <TextField label="From (IST)" type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} />
        <TextField label="To (IST)" type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} />
        <Button className="self-end" onClick={load}>Show</Button>
      </TableToolbar>
      {error ? <ErrorState description={error} onRetry={load} /> : !g ? <TableSkeleton rows={3} columns={6} /> : (
        <>
          <TableContainer attached>
            <table className="ui-table">
              <thead>
                <tr>
                  <th scope="col">Link</th>
                  <th scope="col">Now</th>
                  <th scope="col">Availability</th>
                  <th scope="col">Down</th>
                  <th scope="col">Outages</th>
                  <th scope="col">Maintenance</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td className="ui-cell-primary">Combined (any link up)</td>
                  <td><StateTag map={LINK_STATE} state={g.current_state} /></td>
                  <FigureCells fig={combined} target={g.combined_target_pct} />
                </tr>
                {g.members.map((m) => (
                  <tr key={m.id}>
                    <td className="ui-cell-primary">
                      <Tag className="mr-1.5">{ROLE_LABEL[m.role] || m.role}</Tag>
                      <Link to={`/inventory/${m.device_id}`}>{m.device_label || m.ip_address}</Link> · {m.interface}
                      <span className="ui-meta block">
                        {[m.isp_name, m.circuit_id].filter(Boolean).join(' · ') || 'No ISP recorded'}
                      </span>
                    </td>
                    <td>
                      <StateTag map={MEMBER_STATE} state={m.current_state} />
                      {m.state_since && <span className="ui-meta block">since {fmtIst(m.state_since)}</span>}
                    </td>
                    <FigureCells fig={pf?.members?.[String(m.id)]} target={m.target_pct} />
                  </tr>
                ))}
              </tbody>
            </table>
            {pf && <TableFooter left={`${fmtIst(pf.start)} → ${fmtIst(pf.end)}`} />}
          </TableContainer>
          <p className="text-[12.5px] font-medium mt-4 mb-1.5">Outage log</p>
          {log.length === 0 ? <p className="ui-meta m-0">No outages in this range.</p> : (
            <TableContainer maxHeight="40vh">
              <table className="ui-table">
                <thead>
                  <tr><th scope="col">Link</th><th scope="col">From (IST)</th><th scope="col">To</th><th scope="col">Lasted</th></tr>
                </thead>
                <tbody>
                  {log.slice(0, 300).map((o, i) => (
                    <tr key={i}>
                      <td>{o.m ? `${o.m.device_label || o.m.ip_address} · ${o.m.interface}` : <strong>All links down</strong>}</td>
                      <td className="ui-num text-[12px]">{fmtIst(o.from)}</td>
                      <td className="ui-num text-[12px]">{o.ongoing ? <Tag tone="danger">Ongoing</Tag> : fmtIst(o.to)}</td>
                      <td className="ui-num text-[12px]">{fmtDuration(o.seconds)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableContainer>
          )}
        </>
      )}
    </Card>
  )
}

export default function LinkGroups({ canWrite, version, deviceId }) {
  const toast = useToast()
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const [selected, setSelected] = useState(null)
  const [editing, setEditing] = useState(null)
  const [confirm, setConfirm] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    api.get('/link-groups', { params: { figures: true, ...(deviceId ? { device_id: deviceId } : {}) } })
      .then((r) => { setRows(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [deviceId])
  useEffect(() => { load() }, [load, version])

  const remove = async () => {
    setBusy(true)
    try {
      await api.delete(`/link-groups/${confirm.id}`)
      toast.success('Link group deleted')
      if (selected === confirm.id) setSelected(null)
      setConfirm(null)
      load()
    } catch (err) {
      toast.error('Unable to delete the link group', friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      {canWrite && !deviceId && (
        <TableToolbar>
          <Button className="ml-auto" variant="primary" icon={Plus} onClick={() => setEditing('new')}>New link group</Button>
        </TableToolbar>
      )}
      <TableContainer attached={canWrite && !deviceId}>
        {error ? <ErrorState description={error} onRetry={load} /> : !rows ? <TableSkeleton rows={3} columns={5} /> : (
          <table className="ui-table">
            <thead>
              <tr>
                <th scope="col">Group</th>
                <th scope="col">Now</th>
                <th scope="col">Links</th>
                <th scope="col">Combined this period</th>
                <th scope="col">Per link</th>
                {canWrite && <th className="ui-cell-actions" scope="col">Actions</th>}
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={6} style={{ height: 'auto' }}>
                  <EmptyState icon={Cable} title="No link groups"
                              description={deviceId ? 'None of this device’s interfaces is part of a link group.' : 'Group a site’s primary and backup circuits to measure them together and per ISP.'} />
                </td></tr>
              ) : rows.map((g) => {
                const pf = g.period_figures
                return (
                  <tr key={g.id} onClick={() => setSelected(g.id)} style={{ cursor: 'pointer', opacity: g.enabled ? 1 : 0.6 }}>
                    <td className="ui-cell-primary">
                      {g.name}
                      <span className="ui-meta block">{[g.site, PERIOD_LABEL[g.period]].filter(Boolean).join(' · ')}</span>
                    </td>
                    <td><StateTag map={LINK_STATE} state={g.current_state} /></td>
                    <td className="text-[12px]">
                      {g.members.map((m) => (
                        <span key={m.id} className="flex items-center gap-1.5">
                          <StateTag map={MEMBER_STATE} state={m.current_state} />
                          <span className="truncate">{ROLE_LABEL[m.role]}: {m.device_label || m.ip_address} · {m.interface}</span>
                        </span>
                      ))}
                    </td>
                    <td className="ui-num">
                      {fmtPct(pf?.combined?.availability_pct)}
                      {g.combined_target_pct != null && <span className="ui-meta block">target {g.combined_target_pct}%</span>}
                    </td>
                    <td className="ui-num text-[12px]">
                      {g.members.map((m) => {
                        const f = pf?.members?.[String(m.id)]
                        const miss = m.target_pct != null && f?.availability_pct != null && f.availability_pct < m.target_pct
                        return (
                          <span key={m.id} className="block" style={{ color: miss ? 'var(--danger)' : undefined }}>
                            {m.isp_name || m.interface}: {fmtPct(f?.availability_pct)}
                          </span>
                        )
                      })}
                    </td>
                    {canWrite && (
                      <td className="ui-cell-actions" onClick={(e) => e.stopPropagation()}>
                        <ActionMenu label={`Actions for ${g.name}`} items={[
                          { label: 'Edit', icon: Pencil, onSelect: () => setEditing(g) },
                          { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setConfirm(g) },
                        ]} />
                      </td>
                    )}
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
        {rows && <TableFooter left={`${rows.length} link group${rows.length === 1 ? '' : 's'}`} />}
      </TableContainer>

      {selected && <LinkGroupDetail key={selected} groupId={selected} onClose={() => setSelected(null)} />}
      {editing && (
        <LinkGroupEditor group={editing === 'new' ? null : editing} onClose={() => setEditing(null)} onSaved={load} />
      )}
      <ConfirmDialog
        open={Boolean(confirm)} onClose={() => setConfirm(null)} onConfirm={remove} loading={busy}
        title={`Delete “${confirm?.name}”?`} confirmLabel="Delete"
        message="The group and its recorded link states are deleted. Interfaces and their history are not affected."
      />
    </>
  )
}

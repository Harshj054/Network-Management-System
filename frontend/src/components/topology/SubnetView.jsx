import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ChevronDown, ChevronRight, Network, Pencil, Plus, RefreshCw, Trash2 } from 'lucide-react'
import api from '../../api'
import { ConfirmDialog, EmptyState, Modal } from '../ui'
import { deviceName } from '../../utils/device'
import { fmtTime } from './linkLegend'

const SOURCE = {
  connected: { label: 'Connected', color: 'var(--success)' },
  route: { label: 'Route', color: 'var(--info, #2563eb)' },
  manual: { label: 'Manual', color: 'var(--accent-text)' },
}

function Badge({ source }) {
  const m = SOURCE[source] || { label: source, color: 'var(--text-muted)' }
  return (
    <span style={{
      fontSize: 10, fontWeight: 700, letterSpacing: '.06em', textTransform: 'uppercase',
      color: m.color, border: `1px solid ${m.color}`, borderRadius: 4, padding: '1px 6px',
    }}>{m.label}</span>
  )
}

function DeviceList({ ids, devices }) {
  if (!ids.length) return <div style={{ color: 'var(--text-muted)', fontSize: 12, padding: '6px 0' }}>No devices</div>
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: 6, padding: '6px 0' }}>
      {ids.map((id) => {
        const d = devices[id]
        if (!d) return null
        return (
          <Link key={id} to={`/inventory/${id}`} style={{
            display: 'flex', gap: 6, alignItems: 'center', fontSize: 12, padding: '4px 8px',
            border: '1px solid var(--border)', borderRadius: 6, color: 'var(--text-primary)', textDecoration: 'none',
          }}>
            <span className={`nstat-chip nstat-chip-${d.status === 'up' ? 'up' : d.status === 'down' ? 'down' : 'unknown'}`} aria-hidden="true" />
            <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{deviceName(d)}</span>
            <span style={{ fontFamily: "'Fira Code',monospace", fontSize: 10.5, color: 'var(--text-muted)' }}>{d.ip_address}</span>
          </Link>
        )
      })}
    </div>
  )
}

function SubnetForm({ initial, onClose, onSaved }) {
  const [f, setF] = useState({
    cidr: initial?.cidr || '', name: initial?.name || '',
    vlan: initial?.vlan ?? '', gateway_ip: initial?.gateway_ip || '',
  })
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const save = async () => {
    setBusy(true); setErr(null)
    const body = { cidr: f.cidr.trim(), name: f.name.trim() || null,
      vlan: f.vlan === '' ? null : Number(f.vlan), gateway_ip: f.gateway_ip.trim() || null }
    try {
      if (initial?.id) await api.put(`/topology/subnets/${initial.id}`, body)
      else await api.post('/topology/subnets', body)
      onSaved()
    } catch (e) {
      const d = e.response?.data?.detail
      setErr(Array.isArray(d) ? d.map((x) => x.msg).join('; ') : d || 'Save failed')
    } finally { setBusy(false) }
  }
  return (
    <Modal open onClose={onClose} title={initial?.id ? `Edit ${initial.cidr}` : 'Add subnet'} size="sm"
      footer={<>
        <button className="ui-btn ui-btn-sm" onClick={onClose}>Cancel</button>
        <button className="ui-btn ui-btn-sm ui-btn-primary" onClick={save} disabled={busy || !f.cidr.trim()}>Save</button>
      </>}>
      <div style={{ display: 'grid', gap: 10 }}>
        <label className="ui-label">Subnet (CIDR)
          <input className="ui-input" value={f.cidr} disabled={!!initial?.id} placeholder="10.20.0.0/24"
            onChange={(e) => setF({ ...f, cidr: e.target.value })} />
        </label>
        <label className="ui-label">Name
          <input className="ui-input" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} />
        </label>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
          <label className="ui-label">VLAN
            <input className="ui-input" type="number" min="0" max="4095" value={f.vlan}
              onChange={(e) => setF({ ...f, vlan: e.target.value })} />
          </label>
          <label className="ui-label">Gateway
            <input className="ui-input" value={f.gateway_ip} onChange={(e) => setF({ ...f, gateway_ip: e.target.value })} />
          </label>
        </div>
        {err && <p style={{ color: 'var(--danger)', margin: 0 }}>{err}</p>}
      </div>
    </Modal>
  )
}

/** Subnet/segment view (Task 6.2): subnets learned from interface addresses
 *  and routes, plus manual ones, each with the devices that fall inside. */
export default function SubnetView({ scopeIds, isAdmin }) {
  const [data, setData] = useState(null)
  const [devices, setDevices] = useState({})
  const [open, setOpen] = useState(() => new Set())
  const [filter, setFilter] = useState('')
  const [editing, setEditing] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const [error, setError] = useState(null)

  const [reload, setReload] = useState(0)
  const load = useCallback(() => setReload((n) => n + 1), [])
  useEffect(() => {
    let live = true
    Promise.all([api.get('/topology/subnets'), api.get('/devices')])
      .then(([s, d]) => {
        if (!live) return
        setDevices(Object.fromEntries(d.data.map((x) => [x.id, x])))
        setData(s.data); setError(null)
      })
      .catch((e) => { if (live) setError(e.response?.data?.detail || 'Could not load subnets') })
    return () => { live = false }
  }, [reload])

  const inScope = useCallback((ids) => (scopeIds ? ids.filter((i) => scopeIds.has(i)) : ids), [scopeIds])

  const rows = useMemo(() => {
    if (!data) return []
    const q = filter.trim().toLowerCase()
    return data.subnets
      .map((s) => ({ ...s, ids: inScope(s.device_ids) }))
      .filter((s) => !scopeIds || s.ids.length || s.source === 'manual')
      .filter((s) => !q || s.cidr.includes(q) || (s.name || '').toLowerCase().includes(q)
        || (s.gateway_ip || '').includes(q))
  }, [data, filter, inScope, scopeIds])

  const unassigned = useMemo(() => (data ? inScope(data.unassigned_device_ids) : []), [data, inScope])

  const toggle = (id) => setOpen((o) => {
    const n = new Set(o)
    if (n.has(id)) n.delete(id); else n.add(id)
    return n
  })

  const remove = async () => {
    try { await api.delete(`/topology/subnets/${deleting.id}`); setDeleting(null); load() }
    catch (e) { setError(e.response?.data?.detail || 'Delete failed'); setDeleting(null) }
  }

  if (error && !data) return <EmptyState icon={Network} title="Subnets unavailable" description={error} />
  if (!data) return <div style={{ padding: 20, color: 'var(--text-muted)' }}>Loading subnets…</div>

  return (
    <div style={{ flex: 1, minHeight: 0, overflow: 'auto', border: '1px solid var(--border)', borderRadius: 11, background: 'var(--bg-surface)', padding: 12 }}>
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 10 }}>
        <input className="ui-input" style={{ maxWidth: 260, height: 30 }} placeholder="Filter by subnet, name or gateway"
          value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter subnets" />
        <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>{rows.length} subnets · {unassigned.length} devices in none</span>
        <div style={{ flex: 1 }} />
        <button className="ui-icon-btn ui-icon-btn-sm" onClick={load} aria-label="Refresh subnets"><RefreshCw size={14} /></button>
        {isAdmin && (
          <button className="ui-btn ui-btn-sm ui-btn-primary" onClick={() => setEditing({})}><Plus size={13} /> Add subnet</button>
        )}
      </div>
      {error && <p style={{ color: 'var(--danger)' }}>{error}</p>}
      {rows.length === 0 && (
        <EmptyState icon={Network} title="No subnets yet"
          description="Subnets are learned from interface addresses and routing tables when topology discovery runs." />
      )}
      {rows.map((s) => (
        <div key={s.id} style={{ borderTop: '1px solid var(--border)', padding: '7px 2px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => toggle(s.id)}
              aria-expanded={open.has(s.id)} aria-label={`Devices in ${s.cidr}`}>
              {open.has(s.id) ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            </button>
            <span style={{ fontFamily: "'Fira Code',monospace", fontWeight: 600, minWidth: 150 }}>{s.cidr}</span>
            <Badge source={s.source} />
            <span style={{ flex: 1, fontSize: 12.5 }}>{s.name || ''}{s.vlan != null && <span style={{ color: 'var(--text-muted)' }}> · VLAN {s.vlan}</span>}</span>
            {s.gateway_ip && <span style={{ fontSize: 11.5, color: 'var(--text-muted)' }}>gw {s.gateway_ip}</span>}
            <span style={{ fontSize: 12, minWidth: 90, textAlign: 'right' }}>{s.ids.length} device{s.ids.length === 1 ? '' : 's'}</span>
            <span style={{ fontSize: 11, color: 'var(--text-muted)', minWidth: 140 }} title="Last seen">{fmtTime(s.last_seen_at)}</span>
            {isAdmin && (
              <>
                <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => setEditing(s)} aria-label={`Edit ${s.cidr}`}><Pencil size={13} /></button>
                <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => setDeleting(s)} aria-label={`Delete ${s.cidr}`}><Trash2 size={13} /></button>
              </>
            )}
          </div>
          {open.has(s.id) && <DeviceList ids={s.ids} devices={devices} />}
        </div>
      ))}
      {unassigned.length > 0 && (
        <div style={{ borderTop: '1px solid var(--border)', padding: '7px 2px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => toggle('none')} aria-expanded={open.has('none')}>
              {open.has('none') ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            </button>
            <span style={{ fontWeight: 600 }}>Not in any known subnet</span>
            <span style={{ flex: 1 }} />
            <span style={{ fontSize: 12 }}>{unassigned.length} devices</span>
          </div>
          {open.has('none') && <DeviceList ids={unassigned} devices={devices} />}
        </div>
      )}
      {editing && <SubnetForm initial={editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); load() }} />}
      <ConfirmDialog open={!!deleting} onClose={() => setDeleting(null)} onConfirm={remove}
        title={`Delete ${deleting?.cidr}?`}
        message={deleting?.source === 'manual' ? 'The subnet is removed.' : 'Discovery will learn it again on its next pass if it still exists.'}
        confirmLabel="Delete" tone="danger" />
    </div>
  )
}

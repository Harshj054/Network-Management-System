import { Fragment, useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Bell, BellOff, ChevronDown, ChevronRight, GitBranch, Pencil, Save } from 'lucide-react'
import api from '../../api'
import { deviceName } from '../../utils/device'
import {
  Button, Card, CardHeader, ErrorState, SearchInput, SeverityBadge, TableContainer, TableFooter,
  TableSkeleton, Tag, friendlyError, severityMeta, useToast,
} from '../ui'
import BindingDialog from './BindingDialog'
import { OFF_REASON, fmtValue, levelSummary, useCatalog } from './thresholds'

/** A bell in the colour of the open alarm, struck through when switched off. */
export function AlarmBell({ alarm, active, title }) {
  if (alarm) {
    const m = severityMeta(alarm.severity)
    return (
      <span title={title || `${m.label} alarm open${alarm.state === 'suppressed' ? ' (suppressed)' : ''}`}
            style={{ color: m.bar, opacity: alarm.state === 'suppressed' ? 0.5 : 1 }} className="inline-flex">
        <Bell size={14} fill="currentColor" aria-label={`${m.label} alarm`} />
      </span>
    )
  }
  if (active === false) {
    return <span title={title || 'Not alarming'} style={{ color: 'var(--text-muted)' }} className="inline-flex"><BellOff size={14} aria-label="Not alarming" /></span>
  }
  return <span title={title || 'Watching — within limits'} style={{ color: 'var(--success)' }} className="inline-flex"><Bell size={14} aria-label="Within limits" /></span>
}

function ParentPicker({ device, canEdit, onChanged }) {
  const toast = useToast()
  const [devices, setDevices] = useState([])
  const [value, setValue] = useState(device.parent_device_id ?? '')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    api.get('/devices').then((r) => setDevices((r.data || []).filter((d) => d.id !== device.id))).catch(() => {})
  }, [device.id])
  const current = devices.find((d) => d.id === device.parent_device_id)
  const dirty = String(value) !== String(device.parent_device_id ?? '')

  const save = async () => {
    setBusy(true)
    try {
      const r = await api.put(`/devices/${device.id}`, { parent_device_id: value === '' ? null : Number(value) })
      toast.success(value === '' ? 'Parent removed' : 'Parent set', 'Alarms on this device fold under the parent while it is down.')
      onChanged?.(r.data)
    } catch (err) {
      toast.error('Unable to set the parent', friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card className="p-4 mb-4">
      <CardHeader title={<span className="inline-flex items-center gap-2"><GitBranch size={13} /> Upstream parent</span>} />
      <p className="ui-meta mt-1 mb-2">
        The device this one is reached through. While the parent is down, this device’s alarms are folded under the parent’s.
      </p>
      {canEdit ? (
        <div className="flex items-center gap-2 flex-wrap">
          <select className="ui-select" style={{ minWidth: 280 }} value={value} aria-label="Parent device"
                  onChange={(e) => setValue(e.target.value)}>
            <option value="">No parent (top of the tree)</option>
            {devices.map((d) => <option key={d.id} value={d.id}>{deviceName(d)} ({d.ip_address})</option>)}
          </select>
          <Button size="sm" variant="primary" icon={Save} onClick={save} loading={busy} disabled={!dirty}>Save</Button>
          <Link to="/topology" className="ui-meta" style={{ color: 'var(--accent-text)' }}>Suggest from topology</Link>
        </div>
      ) : (
        <p className="text-[13px]">
          {current ? <Link to={`/inventory/${current.id}`} style={{ color: 'var(--accent-text)' }}>{deviceName(current)}</Link>
            : 'None'}
        </p>
      )}
    </Card>
  )
}

function SourceCell({ row }) {
  if (row.off_reason) {
    return (
      <span className="text-[12px]">
        <Tag tone={row.off_reason === 'disabled' ? 'warning' : 'neutral'}>{OFF_REASON[row.off_reason] || row.off_reason}</Tag>
        {row.source && <span className="ui-meta block">from {row.source.label}</span>}
      </span>
    )
  }
  return (
    <span className="text-[12px]">
      <span style={{ color: 'var(--text-primary)' }}>{row.profile_name}</span>
      <span className="ui-meta block">from {row.source?.label || '—'}</span>
    </span>
  )
}

function Row({ row, unit, name, sub, depth = 0, canEdit, onEdit, expandable, open, onToggle }) {
  return (
    <tr>
      <td style={{ paddingLeft: 12 + depth * 22 }}>
        <span className="inline-flex items-center gap-1.5">
          {expandable ? (
            <button type="button" onClick={onToggle} aria-expanded={open}
                    aria-label={open ? 'Hide objects' : 'Show objects'}
                    style={{ background: 'none', border: 0, cursor: 'pointer', color: 'var(--text-secondary)', padding: 0 }}>
              {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
            </button>
          ) : <span style={{ width: 14 }} />}
          <AlarmBell alarm={row.alarm} active={row.active} />
          <span className={depth ? 'ui-cell-mono text-[12.5px]' : 'ui-cell-primary'}>{name}</span>
        </span>
        {sub && <span className="ui-meta block" style={{ paddingLeft: 36 }}>{sub}</span>}
      </td>
      <td className="ui-num text-[12.5px]">{row.value === undefined ? '' : fmtValue(row.value, unit)}</td>
      <td><SourceCell row={row} /></td>
      <td className="text-[12px]">{row.active ? levelSummary(row.levels, row.polarity, unit) : <span className="ui-meta">—</span>}</td>
      <td>{row.alarm ? <SeverityBadge severity={row.alarm.severity} /> : null}</td>
      {canEdit && (
        <td className="ui-cell-actions">
          {onEdit && (
            <Button size="sm" variant="ghost" icon={Pencil} onClick={onEdit}>
              {row.own_binding_id ? 'Change' : 'Override'}
            </Button>
          )}
        </td>
      )}
    </tr>
  )
}

/** Device detail › Thresholds: what applies to each metric and object, where
 *  it comes from, its latest value and alarm, with overrides. */
export default function DeviceThresholds({ device, user, onDeviceChanged }) {
  const catalog = useCatalog()
  const isAdmin = user?.role === 'admin'
  const canEdit = isAdmin || user?.role === 'operator'
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [open, setOpen] = useState(() => new Set())
  const [search, setSearch] = useState('')
  const [editing, setEditing] = useState(null)

  const load = useCallback(() => {
    api.get('/thresholds/effective', { params: { device_id: device.id } })
      .then((r) => { setData(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [device.id])
  useEffect(() => { load() }, [load])

  const toggle = (m) => setOpen((s) => {
    const n = new Set(s)
    if (n.has(m)) n.delete(m)
    else n.add(m)
    return n
  })
  const q = search.trim().toLowerCase()
  const metrics = useMemo(() => (data?.metrics || []).map((m) => ({
    ...m,
    shown: q ? m.objects.filter((o) => o.target.toLowerCase().includes(q)) : m.objects,
  })).filter((m) => !q || m.label.toLowerCase().includes(q) || m.shown.length > 0), [data, q])
  const alarming = (data?.metrics || []).reduce((n, m) => n + (m.alarm ? 1 : 0) + m.objects.filter((o) => o.alarm).length, 0)

  const edit = (m, obj) => {
    const target = obj && ['interface', 'mount'].includes(m.label_kind) ? obj.target : null
    const own = (obj || m).own_binding_id
      ? { id: (obj || m).own_binding_id, mode: (obj || m).own_mode, profile_id: (obj || m).profile_id }
      : null
    // What this scope would fall back to with no binding of its own.
    const inherited = own ? 'The group, branch or global setting.' : `${(obj || m).profile_name || OFF_REASON[(obj || m).off_reason] || 'Nothing'}, from ${(obj || m).source?.label || 'nowhere'}.`
    setEditing({
      metric: m.metric, own, inherited,
      scope: { scope_type: 'device', scope_id: device.id, target, label: target ? `${deviceName(device)} › ${target}` : deviceName(device) },
    })
  }

  return (
    <>
      <ParentPicker device={device} canEdit={canEdit} onChanged={onDeviceChanged} />
      <div className="flex items-center gap-3 mb-2 flex-wrap">
        <SearchInput value={search} onChange={setSearch} placeholder="Filter metrics, interfaces, disks…" className="max-w-sm flex-1" />
        {data?.is_critical && <Tag tone="danger">Critical device — critical-device thresholds apply</Tag>}
        {alarming > 0 && <Tag tone="danger">{alarming} alarming</Tag>}
        {isAdmin && <Link to="/thresholds" className="ui-meta ml-auto" style={{ color: 'var(--accent-text)' }}>Manage profiles</Link>}
      </div>
      <TableContainer maxHeight="calc(100vh - 420px)">
        {error ? <ErrorState title="Unable to load thresholds" description={error} onRetry={load} />
          : !data ? <TableSkeleton rows={8} columns={5} /> : (
            <table className="ui-table">
              <thead>
                <tr>
                  <th scope="col">Metric / object</th>
                  <th scope="col" style={{ width: 110 }}>Latest</th>
                  <th scope="col" style={{ width: 210 }}>In force</th>
                  <th scope="col">Levels</th>
                  <th scope="col" style={{ width: 100 }}>Alarm</th>
                  {canEdit && <th className="ui-cell-actions" scope="col">Actions</th>}
                </tr>
              </thead>
              <tbody>
                {metrics.map((m) => {
                  const hasObjects = m.label_kind && m.objects.length > 0
                  const isOpen = open.has(m.metric) || Boolean(q)
                  const objAlarms = m.objects.filter((o) => o.alarm).length
                  return (
                    <Fragment key={m.metric}>
                      <Row
                        row={m.label_kind ? { ...m, value: undefined } : m} unit={m.unit} name={m.label}
                        sub={m.label_kind
                          ? `${m.objects.length} ${m.label_kind}${m.objects.length === 1 ? '' : 's'}${objAlarms ? ` · ${objAlarms} alarming` : ''}${m.live_rate ? ' · live rate' : ''}`
                          : (m.live_rate ? 'live rate' : null)}
                        canEdit={canEdit} onEdit={() => edit(m, null)}
                        expandable={hasObjects} open={isOpen} onToggle={() => toggle(m.metric)}
                      />
                      {hasObjects && isOpen && m.shown.map((o) => (
                        <Row
                          key={`${m.metric}|${o.label_hash}`} row={o} unit={m.unit} name={o.target} depth={1}
                          canEdit={canEdit}
                          onEdit={['interface', 'mount'].includes(m.label_kind) ? () => edit(m, o) : null}
                        />
                      ))}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          )}
        <TableFooter left={data ? `${data.metrics.length} metrics · overrides here beat group, branch and global settings` : 'Loading…'} />
      </TableContainer>
      {editing && (
        <BindingDialog
          scope={editing.scope} metric={editing.metric} catalog={catalog} own={editing.own}
          inherited={editing.inherited} isAdmin={isAdmin}
          onClose={() => setEditing(null)} onSaved={load}
        />
      )}
    </>
  )
}

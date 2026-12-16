import { useCallback, useEffect, useMemo, useState } from 'react'
import { Copy, Gauge, Globe, Layers, Pencil, Plus, ShieldAlert, Sigma, Trash2, Workflow } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import Baselines from './Baselines'
import Rules from './Rules'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import { deviceName } from '../utils/device'
import ProfileEditor from '../components/thresholds/ProfileEditor'
import ScopeThresholds from '../components/thresholds/ScopeThresholds'
import { levelSummary, metricMeta, useCatalog } from '../components/thresholds/thresholds'
import {
  ActionMenu, Button, Callout, Card, CardHeader, ConfirmDialog, EmptyState, ErrorState, Modal, PageHeader,
  SearchInput, SelectField, Switch, TableContainer, TableFooter, TableSkeleton, TableToolbar, Tabs, Tag,
  TextField, friendlyError, useToast,
} from '../components/ui'

/* Threshold Model v2 (RFP #10, #11). Profiles are named level sets; bindings
   attach them to a scope. Most specific wins: device·interface > device >
   branch > group > critical devices > global. */

function Profiles({ catalog }) {
  const toast = useToast()
  const [profiles, setProfiles] = useState(null)
  const [error, setError] = useState(null)
  const [metric, setMetric] = useState('')
  const [search, setSearch] = useState('')
  const [editing, setEditing] = useState(null)   // null | 'new' | profile | {copy}
  const [confirm, setConfirm] = useState(null)
  const [inUse, setInUse] = useState(null)
  const [busy, setBusy] = useState(false)

  const load = useCallback(() => {
    api.get('/thresholds/profiles')
      .then((r) => { setProfiles(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [])
  useEffect(() => { load() }, [load])

  const shown = useMemo(() => {
    const q = search.trim().toLowerCase()
    return (profiles || []).filter((p) => (!metric || p.metric_name === metric)
      && (!q || p.name.toLowerCase().includes(q) || (p.description || '').toLowerCase().includes(q)))
  }, [profiles, metric, search])

  const remove = async () => {
    setBusy(true)
    try {
      await api.delete(`/thresholds/profiles/${confirm.id}`)
      toast.success('Profile deleted')
      setConfirm(null)
      load()
    } catch (err) {
      const d = err?.response?.data?.detail
      if (err?.response?.status === 409 && d && typeof d === 'object') {
        setConfirm(null)
        setInUse({ name: confirm.name, message: d.message, used_by: d.used_by || [] })
      } else {
        toast.error('Unable to delete the profile', friendlyError(err))
      }
    } finally {
      setBusy(false)
    }
  }

  const toggle = async (p) => {
    try {
      await api.put(`/thresholds/profiles/${p.id}`, {
        name: p.name, description: p.description, metric_name: p.metric_name, polarity: p.polarity,
        set_message: p.set_message, reset_message: p.reset_message, enabled: !p.enabled,
        levels: p.levels.map(({ severity, set_value, reset_value }) => ({ severity, set_value, reset_value })),
      })
      load()
    } catch (err) {
      toast.error('Unable to change the profile', friendlyError(err))
    }
  }

  return (
    <>
      <TableToolbar>
        <SearchInput value={search} onChange={setSearch} placeholder="Search profiles…" className="flex-1 min-w-[200px] max-w-sm" />
        <select className="ui-select" style={{ width: 220 }} value={metric} aria-label="Metric" onChange={(e) => setMetric(e.target.value)}>
          <option value="">All metrics</option>
          {(catalog?.metrics || []).map((m) => <option key={m.metric} value={m.metric}>{m.label}</option>)}
        </select>
        <Button className="ml-auto" variant="primary" icon={Plus} onClick={() => setEditing('new')} disabled={!catalog}>New profile</Button>
      </TableToolbar>
      <TableContainer attached maxHeight="calc(100vh - 330px)">
        {error ? <ErrorState title="Unable to load profiles" description={error} onRetry={load} />
          : !profiles || !catalog ? <TableSkeleton rows={6} columns={5} /> : (
            <table className="ui-table">
              <thead>
                <tr>
                  <th scope="col">Profile</th>
                  <th scope="col" style={{ width: 200 }}>Metric</th>
                  <th scope="col">Levels</th>
                  <th scope="col" style={{ width: 90 }}>Used by</th>
                  <th scope="col" style={{ width: 70 }}>On</th>
                  <th className="ui-cell-actions" scope="col">Actions</th>
                </tr>
              </thead>
              <tbody>
                {shown.length === 0 ? (
                  <tr><td colSpan={6} style={{ height: 'auto' }}>
                    <EmptyState icon={Gauge} title={profiles.length ? 'No profiles match' : 'No threshold profiles yet'}
                                description="A profile is a named set of levels — e.g. CPU: major at 85 %, critical at 95 %."
                                action={<Button size="sm" variant="primary" icon={Plus} onClick={() => setEditing('new')}>New profile</Button>} />
                  </td></tr>
                ) : shown.map((p) => {
                  const m = metricMeta(catalog, p.metric_name)
                  return (
                    <tr key={p.id} style={{ opacity: p.enabled ? 1 : 0.6 }}>
                      <td className="ui-cell-primary">
                        {p.name}
                        {p.description && <span className="ui-meta block truncate" title={p.description}>{p.description}</span>}
                      </td>
                      <td className="text-[12.5px]">
                        {m.label}
                        {m.label_kind && <span className="ui-meta block">per {m.label_kind}</span>}
                      </td>
                      <td className="text-[12px]">{levelSummary(p.levels, p.polarity, p.unit ?? m.unit)}</td>
                      <td className="ui-num">{p.used_by ? <Tag tone="accent">{p.used_by}</Tag> : <span className="ui-meta">0</span>}</td>
                      <td><Switch checked={p.enabled} onChange={() => toggle(p)} label={p.enabled ? 'On' : 'Off'} /></td>
                      <td className="ui-cell-actions">
                        <span className="ui-row-action inline-flex">
                          <ActionMenu label="Profile actions" items={[
                            { label: 'Edit', icon: Pencil, onSelect: () => setEditing(p) },
                            { label: 'Duplicate', icon: Copy, onSelect: () => setEditing({ copy: p }) },
                            { label: 'Delete', icon: Trash2, danger: true, onSelect: () => setConfirm(p) },
                          ]} />
                        </span>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        <TableFooter left={profiles ? `${shown.length} of ${profiles.length} profile${profiles.length === 1 ? '' : 's'}` : 'Loading…'} />
      </TableContainer>

      {editing && (
        <ProfileEditor
          catalog={catalog}
          profile={editing === 'new' || editing.copy ? null : editing}
          initial={editing.copy ? { ...editing.copy, name: `${editing.copy.name} (copy)` } : null}
          onClose={() => setEditing(null)} onSaved={load}
        />
      )}
      <ConfirmDialog
        open={Boolean(confirm)} onClose={() => setConfirm(null)} onConfirm={remove} loading={busy} icon={Trash2}
        title="Delete threshold profile" confirmLabel="Delete profile"
        message={confirm ? `“${confirm.name}” will be deleted. A profile still bound anywhere cannot be deleted.` : ''}
      />
      {inUse && (
        <ConfirmDialog
          open onClose={() => setInUse(null)} onConfirm={() => setInUse(null)} tone="primary" icon={ShieldAlert}
          title={`“${inUse.name}” is in use`} confirmLabel="OK" cancelLabel="Close"
          message={
            <>
              <p className="mb-2">{inUse.message || 'Move these bindings to another profile first.'}</p>
              <ul className="text-[12.5px] list-disc pl-5 max-h-48 overflow-auto">
                {inUse.used_by.map((u) => <li key={u}>{u}</li>)}
              </ul>
            </>
          }
        />
      )}
    </>
  )
}

function BulkApply({ catalog }) {
  const toast = useToast()
  const [devices, setDevices] = useState([])
  const [profiles, setProfiles] = useState([])
  const [selected, setSelected] = useState(() => new Set())
  const [search, setSearch] = useState('')
  const [metric, setMetric] = useState('')
  const [action, setAction] = useState('')
  const [targets, setTargets] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    api.get('/devices').then((r) => setDevices(r.data || [])).catch(() => {})
    api.get('/thresholds/profiles').then((r) => setProfiles(r.data || [])).catch(() => {})
  }, [])
  const meta = metricMeta(catalog, metric)
  const forMetric = profiles.filter((p) => p.metric_name === metric)
  const q = search.trim().toLowerCase()
  const shown = devices.filter((d) => !q || deviceName(d).toLowerCase().includes(q) || (d.ip_address || '').includes(q))
  const toggle = (id) => setSelected((s) => {
    const n = new Set(s)
    if (n.has(id)) n.delete(id)
    else n.add(id)
    return n
  })

  const apply = async () => {
    setError('')
    if (!metric) return setError('Choose a metric.')
    if (!action) return setError('Choose what to do.')
    if (!selected.size) return setError('Select at least one device.')
    const t = targets.split(',').map((x) => x.trim()).filter(Boolean)
    const body = {
      device_ids: [...selected], metric_name: metric,
      ...(t.length ? { targets: t } : {}),
      ...(action === 'reset' ? { reset: true, mode: 'apply' }
        : action === 'disable' ? { mode: 'disable' }
          : { mode: 'apply', profile_id: Number(action) }),
    }
    setBusy(true)
    try {
      const r = await api.post('/thresholds/bindings/bulk', body)
      toast.success('Thresholds updated', `${r.data.changed} binding${r.data.changed === 1 ? '' : 's'} changed.`)
    } catch (err) {
      setError(friendlyError(err, 'The change could not be applied.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid gap-5" style={{ gridTemplateColumns: 'minmax(300px, 380px) 1fr' }}>
      <Card className="p-5 self-start">
        <CardHeader title="Apply to many devices" />
        <div className="space-y-3 mt-3">
          {error && <Callout tone="danger">{error}</Callout>}
          <SelectField label="Metric" value={metric} onChange={(e) => { setMetric(e.target.value); setAction('') }}>
            <option value="">Choose…</option>
            {(catalog?.metrics || []).map((m) => <option key={m.metric} value={m.metric}>{m.label}</option>)}
          </SelectField>
          <SelectField label="Do" value={action} onChange={(e) => setAction(e.target.value)} disabled={!metric}>
            <option value="">Choose…</option>
            {forMetric.map((p) => <option key={p.id} value={p.id}>Apply “{p.name}”</option>)}
            <option value="disable">Don&apos;t alarm</option>
            <option value="reset">Remove device overrides (inherit again)</option>
          </SelectField>
          {meta.label_kind && (
            <TextField label={`Only these ${meta.label_kind}s`} value={targets} onChange={(e) => setTargets(e.target.value)}
                       placeholder={meta.label_kind === 'mount' ? '/, /var' : 'Gi0/1, Gi0/2'}
                       help={`Comma-separated. Empty sets the whole device; each ${meta.label_kind} without its own setting follows it.`} />
          )}
          <Button variant="primary" onClick={apply} loading={busy} disabled={!selected.size}>
            Apply to {selected.size} device{selected.size === 1 ? '' : 's'}
          </Button>
        </div>
      </Card>
      <div>
        <TableToolbar>
          <SearchInput value={search} onChange={setSearch} placeholder="Filter devices…" className="flex-1 max-w-sm" />
          <Button size="sm" variant="ghost" onClick={() => setSelected(new Set(shown.map((d) => d.id)))}>Select shown</Button>
          <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>Clear</Button>
        </TableToolbar>
        <TableContainer attached maxHeight="calc(100vh - 360px)">
          <table className="ui-table">
            <thead><tr><th style={{ width: 36 }} aria-label="Select" /><th scope="col">Device</th><th scope="col">IP</th><th scope="col">Type</th></tr></thead>
            <tbody>
              {shown.map((d) => (
                <tr key={d.id} onClick={() => toggle(d.id)} style={{ cursor: 'pointer' }}>
                  <td><input type="checkbox" className="ui-check" checked={selected.has(d.id)} onChange={() => toggle(d.id)}
                             onClick={(e) => e.stopPropagation()} aria-label={`Select ${deviceName(d)}`} /></td>
                  <td className="ui-cell-primary">{deviceName(d)}{d.is_critical && <Tag tone="danger" className="ml-2">critical</Tag>}</td>
                  <td className="ui-cell-mono">{d.ip_address}</td>
                  <td className="text-[12px]">{d.device_type || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <TableFooter left={`${selected.size} selected · ${shown.length} shown`} />
        </TableContainer>
      </div>
    </div>
  )
}

/* Thresholds & rules: everything that decides when a metric raises an alarm.
   Static profiles and their global / critical-device defaults (admins), the
   statistical (sigma) profiles formerly at /baselines, and the scoped rules
   formerly at /rules (everyone; editing stays admin-only inside each). Bulk
   apply is a drawer from the header. Old links keep working: ?tab=global /
   critical open Defaults at that section, ?tab=bulk opens the drawer. */
const TAB_ALIASES = { global: 'defaults', critical: 'defaults', bulk: 'profiles', baselines: 'dynamic' }

export default function Thresholds() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  // Only the admin tabs (Profiles, Defaults, Bulk apply) use the catalog, and the API gives it to admins.
  const catalog = useCatalog(isAdmin)
  const [params] = useSearchParams()
  const tabs = [
    ...(isAdmin ? [
      { key: 'profiles', label: 'Profiles', icon: Gauge },
      { key: 'defaults', label: 'Defaults', icon: Globe },
    ] : []),
    { key: 'dynamic', label: 'Dynamic (sigma)', icon: Sigma },
    { key: 'rules', label: 'Rules', icon: Workflow },
  ]
  const asked = params.get('tab')
  const wanted = TAB_ALIASES[asked] || asked || (window.location.hash === '#legacy-rules' ? 'rules' : null)
  const [tab, setTab] = useState(() => (tabs.some((t) => t.key === wanted) ? wanted : tabs[0].key))
  const [bulkOpen, setBulkOpen] = useState(() => isAdmin && asked === 'bulk')
  useEffect(() => {
    if (asked === 'critical') document.getElementById('critical-defaults')?.scrollIntoView({ block: 'start' })
  }, [asked])
  return (
    <div className="anim-fade-up">
      <PageHeader
        title="Thresholds & rules"
        subtitle="When a metric raises an alarm: static profiles and defaults, statistical (sigma) bands, and scoped rules with repeat counters"
        actions={isAdmin && <Button icon={Layers} onClick={() => setBulkOpen(true)}>Bulk apply</Button>}
      />
      <Tabs ariaLabel="Threshold views" value={tab} onChange={setTab} className="mb-4" items={tabs} />
      {tab === 'profiles' && isAdmin && <Profiles catalog={catalog} />}
      {tab === 'defaults' && isAdmin && (
        <div className="space-y-6">
          <section id="global-defaults">
            <h2 className="ui-section-title mb-1 inline-flex items-center gap-2" style={{ fontSize: 14 }}>
              <Globe size={14} aria-hidden="true" /> Global defaults
            </h2>
            <p className="ui-meta mb-3">What every device gets unless something more specific says otherwise. Group and branch settings live on each group’s Settings tab.</p>
            <ScopeThresholds scopeType="global" label="global level" isAdmin={isAdmin} inheritedHint="No threshold: the metric is not alarmed." />
          </section>
          <section id="critical-defaults">
            <h2 className="ui-section-title mb-1 inline-flex items-center gap-2" style={{ fontSize: 14 }}>
              <ShieldAlert size={14} aria-hidden="true" /> Critical devices
            </h2>
            <p className="ui-meta mb-3">Devices marked critical (the same marker Polling uses) get these instead of the global defaults; a group, branch or device setting still wins.</p>
            <ScopeThresholds scopeType="critical" label="critical-device level" isAdmin={isAdmin} inheritedHint="The global default." />
          </section>
        </div>
      )}
      {tab === 'dynamic' && <Baselines embedded />}
      {tab === 'rules' && <Rules embedded />}
      <Modal open={bulkOpen} onClose={() => setBulkOpen(false)} placement="right" size="xl" title="Bulk apply"
             description="Bind a threshold profile to many devices, groups or interfaces at once">
        {bulkOpen && <BulkApply catalog={catalog} />}
      </Modal>
    </div>
  )
}

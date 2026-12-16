import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import {
  ArrowLeft, Copy, FileSpreadsheet, FileText, LayoutDashboard, Lock, Pencil, Plus, RefreshCw,
  Save, Share2, Trash2, Users,
} from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import { hiddenFromUser } from '../utils/access'
import {
  ActionMenu, Button, Card, Checkbox, ConfirmDialog, EmptyState, ErrorState, Modal, PageHeader,
  PanelSkeleton, Tag, TextField, friendlyError, useToast,
} from '../components/ui'
import DashboardGrid from '../components/dashboards/DashboardGrid'
import FilterBar from '../components/dashboards/FilterBar'
import WidgetEditor from '../components/dashboards/WidgetEditor'
import { blankWidget } from '../components/dashboards/layout'
import { FILTER_KEYS, download, parseId, routeId } from '../components/dashboards/constants'

const EDITOR_ROLES = ['admin', 'operator']
const detail = (e) => {
  const d = e?.response?.data?.detail
  return Array.isArray(d) ? d.map((x) => x.msg).join('; ') : d || friendlyError(e)
}

/* ── create / rename / share dialog ─────────────────────────────────── */

function DashboardForm({ open, initial, onClose, onSaved }) {
  const toast = useToast()
  const [name, setName] = useState(initial?.name || '')
  const [description, setDescription] = useState(initial?.description || '')
  const [shared, setShared] = useState(Boolean(initial?.shared))
  const [dynamic, setDynamic] = useState(() => new Set(initial?.filters?.dynamic || ['period', 'group_id', 'location', 'device_type', 'vendor', 'site_id']))
  const [fixed, setFixed] = useState(() => ({ ...(initial?.filters?.fixed || {}) }))
  const [busy, setBusy] = useState(false)

  const submit = async () => {
    setBusy(true)
    try {
      const fx = Object.fromEntries(Object.entries(fixed).filter(([k, v]) => v !== '' && v != null && !dynamic.has(k)))
      if (fx.group_id) fx.group_id = Number(fx.group_id)
      if (fx.site_id) fx.site_id = Number(fx.site_id)
      if (typeof fx.device_ids === 'string') fx.device_ids = fx.device_ids.split(',').map(Number).filter(Boolean)
      const body = { name: name.trim(), description: description.trim() || null, shared,
        filters: { fixed: fx, dynamic: [...dynamic] } }
      const r = initial?.id ? await api.put(`/dashboards/${initial.id}`, body) : await api.post('/dashboards', body)
      toast.success(initial?.id ? 'Dashboard saved' : 'Dashboard created')
      onSaved?.(r.data)
    } catch (e) {
      toast.error('Could not save the dashboard', detail(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} size="lg" icon={LayoutDashboard}
      title={initial?.id ? 'Dashboard settings' : 'New dashboard'}
      footer={<>
        <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={!name.trim()}>
          {initial?.id ? 'Save' : 'Create'}</Button>
      </>}>
      <div className="flex flex-col gap-3">
        <TextField label="Name" required maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
        <TextField label="Description" maxLength={2000} value={description} onChange={(e) => setDescription(e.target.value)} />
        <Checkbox label="Shared" description="Everyone can view it; only you and admins can change it."
          checked={shared} onChange={(e) => setShared(e.target.checked)} />
        <div>
          <span className="ui-label">Filters</span>
          <p className="ui-help m-0 mb-2">Ticked filters can be changed by whoever is viewing. Unticked ones are fixed to the value given here (leave blank for no restriction).</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            {FILTER_KEYS.map((f) => (
              <div key={f.key} className="flex items-center gap-2">
                <input type="checkbox" className="ui-check" id={`dyn-${f.key}`} checked={dynamic.has(f.key)}
                  onChange={(e) => setDynamic((p) => { const n = new Set(p); e.target.checked ? n.add(f.key) : n.delete(f.key); return n })} />
                <label htmlFor={`dyn-${f.key}`} className="text-[12.5px]" style={{ width: 95 }}>{f.label}</label>
                {!dynamic.has(f.key) && (
                  <input className="ui-input" style={{ height: 28, flex: 1 }} aria-label={`Fixed ${f.label}`}
                    placeholder={f.key === 'device_ids' ? '3,7,12' : f.key.endsWith('_id') ? 'ID' : 'Value'}
                    value={Array.isArray(fixed[f.key]) ? fixed[f.key].join(',') : fixed[f.key] ?? ''}
                    onChange={(e) => setFixed((p) => ({ ...p, [f.key]: e.target.value }))} />
                )}
              </div>
            ))}
          </div>
        </div>
      </div>
    </Modal>
  )
}

/* ── list ───────────────────────────────────────────────────────────── */

function DashboardList() {
  const { user } = useAuth()
  const navigate = useNavigate()
  const toast = useToast()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const canCreate = EDITOR_ROLES.includes(user?.role)

  const load = useCallback(() => {
    api.get('/dashboards').then((r) => { setData(r.data); setError(null) }).catch((e) => setError(detail(e)))
  }, [])
  useEffect(() => { load() }, [load])

  const clone = async (d) => {
    try {
      const r = await api.post(d.predefined ? `/dashboards/predefined/${d.key}/clone` : `/dashboards/${d.id}/clone`)
      toast.success('Copy created', r.data.name)
      navigate(`/dashboards/${r.data.id}?edit=1`)
    } catch (e) { toast.error('Could not clone', detail(e)) }
  }
  const remove = async () => {
    try {
      await api.delete(`/dashboards/${deleting.id}`)
      toast.success('Dashboard deleted')
      setDeleting(null)
      load()
    } catch (e) { toast.error('Could not delete', detail(e)) }
  }
  const toggleShare = async (d) => {
    try {
      await api.put(`/dashboards/${d.id}`, { shared: !d.shared })
      toast.success(d.shared ? 'No longer shared' : 'Shared with everyone')
      load()
    } catch (e) { toast.error('Could not change sharing', detail(e)) }
  }

  const card = (d) => (
    <Card key={routeId(d)} interactive onClick={() => navigate(`/dashboards/${routeId(d)}`)} className="p-4 flex flex-col gap-2">
      <div className="flex items-start gap-2">
        <LayoutDashboard size={16} style={{ color: 'var(--accent)', marginTop: 2 }} />
        <div className="min-w-0 flex-1">
          <div className="font-semibold text-[13.5px] truncate">{d.name}</div>
          <div className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
            {d.widget_count ?? d.widgets?.length ?? 0} widget(s)
          </div>
        </div>
        <span onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()} role="presentation">
          <ActionMenu items={[
            canCreate && { label: d.predefined ? 'Clone to edit' : 'Clone', icon: Copy, onSelect: () => clone(d) },
            d.can_edit && { label: 'Settings', icon: Pencil, onSelect: () => setEditing(d) },
            d.can_edit && { label: d.shared ? 'Stop sharing' : 'Share', icon: Share2, onSelect: () => toggleShare(d) },
            d.can_edit && { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setDeleting(d) },
          ].filter(Boolean)} />
        </span>
      </div>
      {d.description && <p className="text-[12.5px] m-0" style={{ color: 'var(--text-secondary)' }}>{d.description}</p>}
      <div className="flex gap-1.5 flex-wrap">
        {d.predefined && <Tag tone="accent"><Lock size={11} aria-hidden="true" /> Predefined</Tag>}
        {!d.predefined && d.shared && <Tag><Users size={11} aria-hidden="true" /> Shared</Tag>}
        {!d.predefined && !d.mine && <Tag>Owner #{d.owner_id}</Tag>}
      </div>
    </Card>
  )

  if (error) return <ErrorState description={error} onRetry={load} />
  if (!data) return <PanelSkeleton />
  const mine = data.dashboards.filter((d) => d.mine)
  const others = data.dashboards.filter((d) => !d.mine)
  const grid = 'grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-3 mb-6'

  return (
    <div className="anim-fade-up">
      <PageHeader title="Dashboards" subtitle="Predefined views and your own drag-and-drop dashboards"
        actions={canCreate && <Button variant="primary" icon={Plus} onClick={() => setCreating(true)}>New dashboard</Button>} />
      <h2 className="ui-meta mb-2">Predefined</h2>
      <div className={grid}>
        {/* The Operations overview (the home page, "/") is the default
            predefined dashboard; it was a separate sidebar entry. */}
        {!hiddenFromUser(user, '/') && (
          <Card interactive onClick={() => navigate('/')} className="p-4 flex flex-col gap-2">
            <div className="flex items-start gap-2">
              <LayoutDashboard size={16} style={{ color: 'var(--accent)', marginTop: 2 }} />
              <div className="min-w-0 flex-1">
                <div className="font-semibold text-[13.5px] truncate">Operations overview</div>
                <div className="text-[12px]" style={{ color: 'var(--text-muted)' }}>Home page · live estate health</div>
              </div>
            </div>
            <p className="text-[12.5px] m-0" style={{ color: 'var(--text-secondary)' }}>
              Availability, open alarms, poller health and utilisation across the estate.
            </p>
            <div className="flex gap-1.5 flex-wrap">
              <Tag tone="accent"><Lock size={11} aria-hidden="true" /> Predefined</Tag><Tag>Default</Tag>
            </div>
          </Card>
        )}
        {data.predefined.map(card)}
      </div>
      <h2 className="ui-meta mb-2">My dashboards</h2>
      {mine.length ? <div className={grid}>{mine.map(card)}</div> : (
        <EmptyState icon={LayoutDashboard} title="No dashboards of your own yet"
          description={canCreate ? 'Create one, or clone a predefined dashboard to start from it.' : 'Viewers can open shared and predefined dashboards.'}
          className="mb-6" />
      )}
      {others.length > 0 && <>
        <h2 className="ui-meta mb-2">Shared with me</h2>
        <div className={grid}>{others.map(card)}</div>
      </>}
      {creating && <DashboardForm open onClose={() => setCreating(false)}
        onSaved={(d) => { setCreating(false); navigate(`/dashboards/${d.id}?edit=1`) }} />}
      {editing && <DashboardForm open initial={editing} onClose={() => setEditing(null)}
        onSaved={() => { setEditing(null); load() }} />}
      <ConfirmDialog open={Boolean(deleting)} onClose={() => setDeleting(null)} onConfirm={remove}
        title="Delete dashboard?" confirmLabel="Delete"
        message={`“${deleting?.name}” and its widgets will be removed. This cannot be undone.`} />
    </div>
  )
}

/* ── view / edit ────────────────────────────────────────────────────── */

function DashboardView({ id }) {
  const { user } = useAuth()
  const navigate = useNavigate()
  const toast = useToast()
  const loc = parseId(id)
  const [dash, setDash] = useState(null)
  const [error, setError] = useState(null)
  const [filters, setFilters] = useState({})
  const [data, setData] = useState({})
  const [loading, setLoading] = useState(false)
  const [editing, setEditing] = useState(() => new URLSearchParams(window.location.search).get('edit') === '1')
  const [widgetModal, setWidgetModal] = useState(null)
  const [settings, setSettings] = useState(false)
  const [deleting, setDeleting] = useState(null)
  const [kpis, setKpis] = useState([])
  const [exporting, setExporting] = useState(null)
  const saveTimer = useRef(null)
  const canCreate = EDITOR_ROLES.includes(user?.role)
  const canEdit = Boolean(dash?.can_edit) && !loc.predefined

  const load = useCallback(() => {
    api.get(loc.base).then((r) => { setDash(r.data); setError(null) })
      .catch((e) => setError(e?.response?.status === 404 ? 'This dashboard does not exist or is not shared with you.' : detail(e)))
  }, [loc.base])
  useEffect(() => { load() }, [load])

  const params = Object.fromEntries(Object.entries(filters).filter(([, v]) => v !== '' && v != null))
  const paramKey = JSON.stringify(params)
  const loadData = useCallback(() => api.get(`${loc.base}/data`, { params: JSON.parse(paramKey) })
      .then((r) => setData(Object.fromEntries(r.data.widgets.map((w) => [w.id, w.data]))))
      .catch((e) => toast.error('Could not load the data', detail(e))), [loc.base, paramKey, toast])
  const refresh = () => { setLoading(true); loadData().finally(() => setLoading(false)) }
  useEffect(() => { if (dash) loadData() }, [dash, loadData])
  useEffect(() => {
    if (editing && canEdit) api.get('/kpis').then((r) => setKpis(r.data || [])).catch(() => {})
  }, [editing, canEdit])
  useEffect(() => () => clearTimeout(saveTimer.current), [])

  const onLayout = (items) => {
    setDash((d) => ({ ...d, widgets: d.widgets.map((w) => {
      const n = items.find((i) => i.id === w.id)
      return n ? { ...w, x: n.x, y: n.y, w: n.w, h: n.h } : w
    }) }))
    clearTimeout(saveTimer.current)
    saveTimer.current = setTimeout(() => {
      api.put(`/dashboards/${dash.id}/layout`, { widgets: items.map(({ id: wid, x, y, w, h }) => ({ id: wid, x, y, w, h })) })
        .catch((e) => { toast.error('Layout not saved', detail(e)); load() })
    }, 600)
  }

  const saveWidget = async (w) => {
    const body = { title: w.title, type: w.type, w: w.w, h: w.h, config: w.config }
    if (w.id) {
      await api.put(`/dashboards/${dash.id}/widgets/${w.id}`, { ...body, x: w.x, y: w.y })
    } else {
      const bottom = Math.max(0, ...dash.widgets.map((x) => x.y + x.h))
      await api.post(`/dashboards/${dash.id}/widgets`, { ...body, x: 0, y: bottom })
    }
    toast.success(w.id ? 'Widget saved' : 'Widget added')
    setWidgetModal(null)
    load()
  }
  const removeWidget = async () => {
    try {
      await api.delete(`/dashboards/${dash.id}/widgets/${deleting.id}`)
      setDeleting(null)
      load()
    } catch (e) { toast.error('Could not delete the widget', detail(e)) }
  }
  const clone = async () => {
    try {
      const r = await api.post(loc.predefined ? `/dashboards/predefined/${loc.key}/clone` : `/dashboards/${dash.id}/clone`)
      toast.success('Copy created — you can edit it now')
      navigate(`/dashboards/${r.data.id}?edit=1`)
    } catch (e) { toast.error('Could not clone', detail(e)) }
  }
  const exportAs = async (fmt) => {
    setExporting(fmt)
    try {
      await download(`${loc.base}/export`, { ...params, format: fmt }, `dashboard.${fmt}`)
    } catch (e) {
      toast.error('Export failed', e?.response?.status ? `HTTP ${e.response.status}` : friendlyError(e))
    } finally { setExporting(null) }
  }

  if (error) return <ErrorState title="Dashboard unavailable" description={error} onRetry={load} />
  if (!dash) return <PanelSkeleton />

  return (
    <div className="anim-fade-up">
      <PageHeader title={dash.name} subtitle={dash.description}
        breadcrumbs={[{ label: 'Dashboards', to: '/dashboards' }, { label: dash.name }]}
        actions={<>
          <Button icon={RefreshCw} onClick={refresh} loading={loading}>Refresh</Button>
          <Button icon={FileText} onClick={() => exportAs('pdf')} loading={exporting === 'pdf'}>PDF</Button>
          <Button icon={FileSpreadsheet} onClick={() => exportAs('xlsx')} loading={exporting === 'xlsx'}>Excel</Button>
          {loc.predefined && canCreate && <Button variant="primary" icon={Copy} onClick={clone}>Clone to edit</Button>}
          {!loc.predefined && canCreate && !canEdit && <Button icon={Copy} onClick={clone}>Clone</Button>}
          {canEdit && !editing && <Button variant="primary" icon={Pencil} onClick={() => setEditing(true)}>Edit</Button>}
          {canEdit && editing && <>
            <Button icon={Pencil} onClick={() => setSettings(true)}>Settings</Button>
            <Button icon={Plus} onClick={() => setWidgetModal(blankWidget())}>Add widget</Button>
            <Button variant="primary" icon={Save} onClick={() => { setEditing(false); navigate(`/dashboards/${id}`, { replace: true }) }}>Done</Button>
          </>}
        </>} />
      <FilterBar dynamic={dash.filters?.dynamic || []} fixed={dash.filters?.fixed} value={filters} onChange={setFilters} />
      {editing && <p className="ui-help mb-2">Drag a widget by its title bar to move it; drag its bottom-right corner to resize. Changes save automatically.</p>}
      {dash.widgets.length === 0 ? (
        <EmptyState icon={LayoutDashboard} title="No widgets yet"
          description={canEdit ? 'Add a table, chart, gauge, map or KPI.' : 'The owner has not added any widgets.'}
          action={canEdit && <Button variant="primary" icon={Plus} onClick={() => { setEditing(true); setWidgetModal(blankWidget()) }}>Add widget</Button>} />
      ) : (
        <DashboardGrid widgets={dash.widgets} data={data} editing={editing && canEdit}
          onLayout={onLayout} onEdit={(w) => setWidgetModal(w)} onDelete={(w) => setDeleting(w)} />
      )}
      {widgetModal && <WidgetEditor open initial={widgetModal} kpis={kpis}
        onClose={() => setWidgetModal(null)} onSave={saveWidget} />}
      {settings && <DashboardForm open initial={dash} onClose={() => setSettings(false)}
        onSaved={() => { setSettings(false); setFilters({}); load() }} />}
      <ConfirmDialog open={Boolean(deleting)} onClose={() => setDeleting(null)} onConfirm={removeWidget}
        title="Delete widget?" confirmLabel="Delete" message={`Remove “${deleting?.title}” from this dashboard?`} />
      {!dash.widgets.length && !canEdit && <Link to="/dashboards" className="ui-meta inline-flex items-center gap-1 mt-3"><ArrowLeft size={12} /> All dashboards</Link>}
    </div>
  )
}

export default function Dashboards() {
  const { id } = useParams()
  return id ? <DashboardView key={id} id={id} /> : <DashboardList />
}

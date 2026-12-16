import { isAuditor } from '../utils/access'
import { useAuth } from '../context/AuthContext'
import GroupSelect from '../components/subnets/GroupSelect'
import useGroupScope from '../components/subnets/useGroupScope'
import { deviceName } from '../utils/device'
import { useState, useEffect, useMemo, useCallback, useRef } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { Link, useNavigate } from 'react-router-dom'
import api from '../api'
import { useRealtime } from '../context/RealtimeContext'
import {
  Plus, Server, Filter, ScanLine, RefreshCw, Trash2, ExternalLink, X, Pencil, Globe,
  List, LayoutGrid, Boxes, ChevronUp, ChevronDown, ShieldAlert, ShieldOff, EyeOff, Eye, Moon, Timer,
  SlidersHorizontal, Download,
} from 'lucide-react'
import VirtualDeviceGrid from '../components/inventory/VirtualDeviceGrid'
import MaintenanceBadge from '../components/maintenance/MaintenanceBadge'
import { deviceTypeLabel } from '../components/topology/deviceTypes'
import UptimeCell from '../components/inventory/UptimeCell'
import CustomFieldsModal from '../components/inventory/CustomFieldsModal'
import { downloadCsv } from '../utils/format'
import BulkPollingDialog from '../components/polling/BulkPollingDialog'
import { COMPONENTS as POLL_COMPONENTS } from '../components/polling/polling'
import InventoryVirt from '../components/virt/InventoryVirt'
import { LIFECYCLE_FILTERS, fmtDay } from '../components/lifecycle/lifecycle'
import {
  PageHeader, Button, SearchInput, SegmentedControl, StatusBadge, Tag,
  TableContainer, TableToolbar, TableFooter, SortHeader, Value,
  EmptyState, ErrorState, Callout, TableSkeleton, Modal, ConfirmDialog,
  ActionMenu, TextField, SelectField, useToast, friendlyError,
} from '../components/ui'

// Deleting at least this many devices asks for DELETE to be typed.
const BULK_TYPE_TO_CONFIRM = 10
// The server takes at most this many devices per bulk-delete request, so a
// larger selection (a discovered /16 can be tens of thousands) goes in batches.
const BULK_DELETE_BATCH = 1000
// Rows requested per page. Virtualization keeps the DOM small; this keeps the
// network payload small too. The server caps it at 500.
const PAGE_SIZE = 500
const ROW_HEIGHT = 44

/* A lifecycle date, coloured once it has passed (end of sale → warning, end of support → danger). */
function LifeDate({ value, support = false }) {
  if (!value) return <Value>{null}</Value>
  const past = String(value).slice(0, 10) <= new Date().toISOString().slice(0, 10)
  return (
    <span
      className="ui-num text-[12px]"
      style={past ? { color: support ? 'var(--danger)' : 'var(--warning)', fontWeight: 600 } : undefined}
      title={past ? (support ? 'Past end of support' : 'Past end of sale') : undefined}
    >
      {fmtDay(value)}
    </span>
  )
}

function namePreview(devices, shown = 3) {
  const names = devices.slice(0, shown).map(deviceName)
  const rest = devices.length - names.length
  return rest > 0 ? `${names.join(', ')} and ${rest} more` : names.join(', ')
}

const VIEW_KEY = 'nms_inventory_view'

const EMPTY_FORM = { ip_address: '', hostname: '', vendor: '', model: '', credential_ids: [] }
const EMPTY_COL_FILTERS = {
  ip_address: '', hostname: '', vendor: '', model: '', device_type: '', os_info: '', serial_number: '', lifecycle: '',
}

/* Status tabs: the everyday lists up front, the rarely opened ones under
   More. When a More list is the one showing, the More tab takes its name, so
   the current filter is always visible. */
const MAIN_TABS = [
  { key: 'all', label: 'All IPs', title: 'Online and offline addresses. Unassigned ones are under More › Inactive IPs' },
  { key: 'up', label: 'Online', title: 'Answered the most recent poll' },
  { key: 'down', label: 'Offline', title: 'Unreachable, but for less than 12 hours' },
  { key: 'critical', label: 'Critical', icon: ShieldAlert, title: 'Marked as critical infrastructure' },
]
const MORE_TABS = [
  { key: 'hidden', label: 'Hidden IPs', icon: EyeOff, title: 'Hidden from the other lists; still monitored' },
  { key: 'inactive', label: 'Inactive IPs', icon: Moon, title: 'No response for over 12 hours' },
]

function StatusTabs({ value, onChange, counts }) {
  const more = MORE_TABS.find((t) => t.key === value)
  return (
    <div className="ui-segmented" role="tablist" aria-label="Filter by status">
      {MAIN_TABS.map((t) => (
        <button
          key={t.key}
          type="button"
          role="tab"
          aria-selected={value === t.key}
          className="ui-segmented-item"
          title={t.title}
          onClick={() => onChange(t.key)}
        >
          {t.icon && <t.icon size={13} aria-hidden="true" />}
          {t.label}
          <span className="ui-segmented-count ui-num">{counts[t.key].toLocaleString()}</span>
        </button>
      ))}
      <ActionMenu
        // Names the list on show, so a screen reader hears where it is.
        label={more ? `${more.label}, more lists` : 'More lists'}
        align="right"
        triggerClassName="ui-segmented-item"
        triggerProps={{ role: 'tab', 'aria-selected': Boolean(more) }}
        trigger={more ? (
          <>
            <more.icon size={13} aria-hidden="true" />
            {more.label}
            <span className="ui-segmented-count ui-num">{counts[more.key].toLocaleString()}</span>
            <ChevronDown size={13} aria-hidden="true" />
          </>
        ) : <>More<ChevronDown size={13} aria-hidden="true" /></>}
        items={MORE_TABS.map((t) => ({
          key: t.key,
          label: t.label,
          icon: t.icon,
          hint: counts[t.key].toLocaleString(),
          active: value === t.key,
          onSelect: () => onChange(t.key),
        }))}
      />
    </div>
  )
}

/** A custom field value as shown in a cell or an export (Task 6.1). */
function customValue(v) {
  if (v === null || v === undefined || v === '') return null
  if (typeof v === 'boolean') return v ? 'Yes' : 'No'
  return String(v)
}

// Rows fetched per request when exporting, and the most an export takes.
const EXPORT_PAGE = 500
const EXPORT_MAX = 50000

const COLUMNS = [
  { key: 'ip_address', label: 'IP address', filterable: true },
  { key: 'hostname', label: 'Name', filterable: true },
  { key: 'vendor', label: 'Vendor', filterable: true },
  { key: 'model', label: 'Model', filterable: true },
  // The poller classifies this from sysObjectID, the Printer MIB and
  // sysDescr, so it is populated for everything that answers SNMP. It was
  // being collected and shown nowhere but the device page.
  { key: 'device_type', label: 'Type', filterable: true },
  // Two different measurements under one heading, each labelled in the
  // cell: an SNMP agent's own sysUpTime, or how long we have observed the
  // current state. A device that is down shows how long it has been down.
  { key: 'uptime', label: 'Uptime / downtime', filterable: false },
  { key: 'os_info', label: 'Operating system', filterable: false },
  { key: 'status', label: 'Status', filterable: false },
  { key: 'snmp_status', label: 'SNMP', filterable: false },
  // Phase 8.4: chassis serial and the model's lifecycle dates.
  { key: 'serial_number', label: 'Serial', filterable: true },
  { key: 'end_of_sale', label: 'End of sale', filterable: false },
  { key: 'last_day_of_support', label: 'Last day of support', filterable: false },
]

export default function Inventory() {
  const { user } = useAuth()
  const [devices, setDevices] = useState([])
  const [total, setTotal] = useState(0)
  const [counts, setCounts] = useState({ all: 0, up: 0, down: 0, inactive: 0, critical: 0, hidden: 0 })
  const [credentials, setCredentials] = useState([])
  const [showModal, setShowModal] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [formError, setFormError] = useState('')
  const [saving, setSaving] = useState(false)
  const [loadError, setLoadError] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(null)
  const [renaming, setRenaming] = useState(null)
  const [newName, setNewName] = useState('')
  const [renameError, setRenameError] = useState('')
  const [renameSaving, setRenameSaving] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [deleteProgress, setDeleteProgress] = useState(null)
  const [confirmBulkDelete, setConfirmBulkDelete] = useState(false)
  // Task 6.1: user-defined columns and the CSV export that carries them.
  const [customFields, setCustomFields] = useState([])
  const [showFields, setShowFields] = useState(false)
  const [exporting, setExporting] = useState(false)
  const { deviceStatuses } = useRealtime()
  const navigate = useNavigate()
  /* The device page's own Web UI tab, opened full-page; its Back button returns
     here. Not a separate viewer: the same panel, settings and remembered port. */
  const openWebUi = (id) => navigate(`/inventory/${id}?tab=webui&view=full`)
  const toast = useToast()
  const [loading, setLoading] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)

  // What is typed, and what the list is filtered by. The list changes only
  // when the user clicks Search or presses Enter, not on every keystroke.
  const [searchDraft, setSearchDraft] = useState('')
  const [globalSearch, setGlobalSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [columnFilters, setColumnFilters] = useState(EMPTY_COL_FILTERS)
  const [showColumnFilters, setShowColumnFilters] = useState(false)
  const [sortKey, setSortKey] = useState('ip_address')
  const [sortDir, setSortDir] = useState('asc')
  // Presentation only. Every other piece of state above is shared by both
  // views, which is what makes switching preserve search/filters/sort/selection.
  // ?view=virt (e.g. the old /virtualization link) wins over the remembered view.
  const [view, setView] = useState(() => {
    const fromUrl = new URLSearchParams(window.location.search).get('view')
    return ['list', 'grid', 'virt'].includes(fromUrl) ? fromUrl : (localStorage.getItem(VIEW_KEY) || 'list')
  })

  const [selectedIds, setSelectedIds] = useState(new Set())
  const [bulkPolling, setBulkPolling] = useState(null)   // component key while the dialog is open
  const [scanningIds, setScanningIds] = useState(new Set())
  const [scanAllLoading, setScanAllLoading] = useState(false)
  const [scanResults, setScanResults] = useState({})
  // "Select all" is a filter, not a list of ids: the server resolves it when
  // an action is taken, so no device ids are downloaded just to tick a box.
  const [allMatching, setAllMatching] = useState(false)

  const { groups, value: groupFilter, setValue: setGroupFilter } = useGroupScope('nms_inventory_group')
  const [, groupId, branchId] = (groupFilter || '').split(':')
  const activeColumnFilters = useMemo(
    () => Object.fromEntries(Object.entries(columnFilters).filter(([, v]) => String(v || '').trim())),
    [columnFilters],
  )
  const queryKey = JSON.stringify([
    globalSearch, statusFilter, activeColumnFilters, groupId || null,
    branchId || null, sortKey, sortDir,
  ])
  const actionFilters = useMemo(() => ({
    q: globalSearch || undefined,
    status: statusFilter,
    column_filters: activeColumnFilters,
    group_id: groupId || undefined,
    branch_id: branchId || undefined,
    sort: sortKey,
    order: sortDir,
  }), [globalSearch, statusFilter, activeColumnFilters, groupId, branchId, sortKey, sortDir])
  const [request, setRequest] = useState({ offset: 0, nonce: 0 })

  // Debounce filter edits: one page request, not one per keystroke.
  useEffect(() => {
    const t = setTimeout(() => {
      setRequest((r) => ({ offset: 0, nonce: r.nonce + 1 }))
    }, 250)
    return () => clearTimeout(t)
  }, [queryKey])

  const loadPage = useCallback(async (offset, replace) => {
    if (offset === 0) setLoading(true)
    else setLoadingMore(true)
    try {
      const res = await api.get('/devices/query', {
        params: {
          limit: PAGE_SIZE,
          offset,
          q: globalSearch || undefined,
          status: statusFilter,
          column_filters: JSON.stringify(activeColumnFilters),
          group_id: groupId || undefined,
          branch_id: branchId || undefined,
          sort: sortKey,
          order: sortDir,
        },
      })
      setDevices((prev) => replace || offset === 0 ? res.data.items : [...prev, ...res.data.items])
      setTotal(res.data.total)
      setCounts(res.data.counts)
      setLoadError(false)
    } catch {
      setLoadError(true)
    } finally {
      setLoading(false)
      setLoadingMore(false)
    }
  }, [globalSearch, statusFilter, activeColumnFilters, groupId, branchId, sortKey, sortDir])

  useEffect(() => { loadPage(request.offset, request.offset === 0) }, [request, loadPage])
  const loadCustomFields = useCallback(() => {
    api.get('/inventory/fields').then((r) => setCustomFields(r.data)).catch(() => {})
  }, [])
  useEffect(() => { loadCustomFields() }, [loadCustomFields])
  const cfColumns = useMemo(
    () => customFields.filter((f) => f.show_in_inventory)
      .map((f) => ({ key: `cf.${f.key}`, fieldKey: f.key, label: f.label })),
    [customFields],
  )

  const exportCsv = async () => {
    setExporting(true)
    try {
      const rows = []
      for (let offset = 0; offset < EXPORT_MAX; offset += EXPORT_PAGE) {
        const res = await api.get('/devices/query', {
          params: {
            limit: EXPORT_PAGE, offset, include_uptime: false,
            q: globalSearch || undefined, status: statusFilter,
            column_filters: JSON.stringify(activeColumnFilters),
            group_id: groupId || undefined, branch_id: branchId || undefined,
            sort: sortKey, order: sortDir,
          },
        })
        rows.push(...res.data.items)
        if (rows.length >= res.data.total || res.data.items.length < EXPORT_PAGE) break
      }
      downloadCsv(`inventory-${new Date().toISOString().slice(0, 10)}.csv`, [
        { label: 'IP address', value: (d) => d.ip_address },
        { label: 'Name', value: (d) => d.display_name || d.hostname },
        { label: 'Hostname', value: (d) => d.hostname },
        { label: 'Vendor', value: (d) => d.vendor },
        { label: 'Model', value: (d) => d.model },
        { label: 'Type', value: (d) => d.device_type },
        { label: 'Operating system', value: (d) => d.os_info },
        { label: 'Status', value: (d) => d.bucket },
        { label: 'SNMP', value: (d) => d.snmp_status },
        { label: 'Serial', value: (d) => d.serial_number },
        { label: 'End of sale', value: (d) => d.end_of_sale },
        { label: 'Last day of support', value: (d) => d.last_day_of_support },
        { label: 'Critical', value: (d) => (d.is_critical ? 'yes' : '') },
        { label: 'Credentials', value: (d) => (d.credential_names || []).join('; ') },
        { label: 'Site id', value: (d) => d.site_id },
        ...customFields.map((f) => ({ label: f.label, value: (d) => customValue(d.custom_fields?.[f.key]) })),
      ], rows)
      toast.success('Inventory exported', `${rows.length.toLocaleString()} devices`)
    } catch (err) {
      toast.error('Export failed', friendlyError(err, 'Try again.'))
    } finally {
      setExporting(false)
    }
  }
  useEffect(() => {
    if (!isAuditor(user)) {
      api.get('/credentials').then((r) => setCredentials(r.data)).catch(() => {})
    }
  }, [])
  const loadAll = () => setRequest((r) => ({ offset: 0, nonce: r.nonce + 1 }))
  const loadMore = useCallback(() => setRequest((r) => (
    r.offset + PAGE_SIZE >= total || loadingMore
      ? r
      : { offset: r.offset + PAGE_SIZE, nonce: r.nonce }
  )), [total, loadingMore])

  const scrollRef = useRef(null)
  const headRef = useRef(null)
  const [headHeight, setHeadHeight] = useState(38)
  useEffect(() => {
    if (headRef.current) setHeadHeight(headRef.current.offsetHeight || 38)
  }, [view, showColumnFilters])

  const handleAdd = async (e) => {
    e.preventDefault()
    setFormError('')
    setSaving(true)
    try {
      await api.post('/devices', form)
      setShowModal(false)
      setForm(EMPTY_FORM)
      loadAll()
      toast.success('Device added', `${deviceName(form)} is now being monitored.`)
    } catch (err) {
      setFormError(friendlyError(err, 'The device could not be added.'))
    } finally {
      setSaving(false)
    }
  }

  const handleDelete = async () => {
    if (!confirmDelete) return
    setDeleting(true)
    try {
      await api.delete(`/devices/${confirmDelete.id}`)
      toast.success('Device removed', `${deviceName(confirmDelete)} was deleted.`)
      setSelectedIds((s) => { const n = new Set(s); n.delete(confirmDelete.id); return n })
      setConfirmDelete(null)
      loadAll()
    } catch (err) {
      toast.error('Unable to delete device', friendlyError(err))
    } finally {
      setDeleting(false)
    }
  }

  const changeView = (next) => {
    setView(next)
    localStorage.setItem(VIEW_KEY, next)
  }

  const toggleSort = (key) => {
    if (sortKey === key) setSortDir(sortDir === 'asc' ? 'desc' : 'asc')
    else { setSortKey(key); setSortDir('asc') }
  }
  const setColFilter = (key, val) => setColumnFilters((p) => ({ ...p, [key]: val }))
  /* Lifecycle filter (Task 8.4): "eos_within:N" / "eol_within:N" carry a day count. */
  const [lifeKind, lifeDaysRaw] = (columnFilters.lifecycle || '').split(':')
  const lifeDays = lifeDaysRaw || '180'
  const setLifecycle = (kind, days = lifeDays) => setColFilter(
    'lifecycle', !kind ? '' : kind.endsWith('_within') ? `${kind}:${Math.max(0, Number(days) || 0)}` : kind,
  )

  const applyResults = useCallback((results) => {
    setScanResults((prev) => {
      const next = { ...prev }
      for (const r of results) next[r.device_id] = r
      return next
    })
    loadAll()
  }, [])

  const forceScan = useCallback(async (deviceIds, opts = {}) => {
    const ids = deviceIds
    if (!opts.all && ids.length) setScanningIds((s) => new Set([...s, ...ids]))
    else if (opts.all) setScanAllLoading(true)
    try {
      const payload = opts.all
        ? { all: true }
        : allMatching
          ? { filters: actionFilters }
          : { device_ids: ids }
      const res = await api.post('/devices/rescan', payload)
      applyResults(res.data)
      const up = res.data.filter((r) => r.status === 'up').length
      toast.success(
        opts.all ? 'Scan complete' : `Scanned ${ids.length} device${ids.length !== 1 ? 's' : ''}`,
        `${up} of ${res.data.length} responded.`
      )
    } catch (err) {
      toast.error('Scan failed', friendlyError(err, 'The scan could not be started.'))
    } finally {
      if (!opts.all && ids.length) setScanningIds((s) => {
        const n = new Set(s)
        ids.forEach((id) => n.delete(id))
        return n
      })
      else if (opts.all) setScanAllLoading(false)
    }
  }, [applyResults, toast, allMatching, actionFilters])

  const toggleSelect = (id) => setSelectedIds((s) => {
    const n = new Set(s)
    if (n.has(id)) n.delete(id); else n.add(id)
    return n
  })

  // The server already filtered and sorted this page. A poll event only
  // patches the status of one row; it never re-walks the list.
  const filtered = devices
  const statusOf = (d) => deviceStatuses[d.id] || d.status

  const rowVirtualizer = useVirtualizer({
    count: devices.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 8,
    scrollMargin: headHeight,
  })
  const virtualRows = view === 'list' ? rowVirtualizer.getVirtualItems() : []
  const lastVirtualIndex = virtualRows.length ? virtualRows[virtualRows.length - 1].index : 0
  useEffect(() => {
    if (view === 'list' && devices.length < total && lastVirtualIndex >= devices.length - 10) {
      loadMore()
    }
  }, [lastVirtualIndex, devices.length, total, view, loadMore])

  const visibleSelected = useMemo(
    () => (allMatching ? [] : devices.filter((d) => selectedIds.has(d.id))),
    [devices, selectedIds, allMatching],
  )
  const selectedCount = allMatching ? total : selectedIds.size
  const hiddenSelectedCount = allMatching ? 0 : selectedIds.size - visibleSelected.length

  const handleBulkDelete = async () => {
    const targets = visibleSelected
    if (!allMatching && targets.length === 0) return
    const count = allMatching ? total : targets.length
    setDeleting(true)
    let done = 0
    try {
      if (allMatching) {
        const res = await api.post('/devices/bulk-delete', { filters: actionFilters })
        done = res.data.deleted
      }
      for (let i = allMatching ? targets.length : 0; i < targets.length; i += BULK_DELETE_BATCH) {
        if (targets.length > BULK_DELETE_BATCH) setDeleteProgress({ done, total: targets.length })
        const batch = targets.slice(i, i + BULK_DELETE_BATCH)
        const res = await api.post('/devices/bulk-delete', { device_ids: batch.map((d) => d.id) })
        done += res.data.deleted
      }
      toast.success(
        `${done.toLocaleString()} device${done !== 1 ? 's' : ''} deleted`,
        'They were removed from inventory along with their monitoring history.',
      )
      setSelectedIds(new Set())
      setAllMatching(false)
      setConfirmBulkDelete(false)
    } catch (err) {
      // Earlier batches are already deleted; say so instead of implying nothing changed.
      toast.error(
        'Unable to delete devices',
        done > 0
          ? `${done.toLocaleString()} of ${count.toLocaleString()} were deleted before this error: ${friendlyError(err)}`
          : friendlyError(err),
      )
      if (done > 0) { setSelectedIds(new Set()); setAllMatching(false) }
    } finally {
      setDeleting(false)
      setDeleteProgress(null)
      if (done > 0) loadAll()
    }
  }

  const toggleSelectAll = () => {
    if (allMatching || (total > 0 && selectedIds.size === devices.length && selectedIds.size === total)) {
      setAllMatching(false)
      setSelectedIds(new Set())
    } else {
      setAllMatching(true)
      setSelectedIds(new Set())
    }
  }

  const statusCounts = counts

  const hasFilters = Boolean(globalSearch.trim()) ||
    statusFilter !== 'all' ||
    Object.values(columnFilters).some((v) => v.trim())

  const clearFilters = () => {
    setColumnFilters(EMPTY_COL_FILTERS)
    setGlobalSearch('')
    setSearchDraft('')
    setStatusFilter('all')
    setAllMatching(false)
    setSelectedIds(new Set())
  }

  /* An auditor scans and deletes, but the server refuses it adding devices or
     running discovery, and logs every refusal. */
  const canAdd = !isAuditor(user)
  // The same roles the server allows to delete devices.
  const canDelete = user?.role === 'admin' || user?.role === 'auditor'
  // The server lets only administrators rename devices.
  const canRename = user?.role === 'admin'
  // Critical and hidden are edits to the device, as a role is.
  const canFlag = user?.role === 'admin' || user?.role === 'operator'
  const [flagging, setFlagging] = useState(false)

  /** Mark/unmark critical or hide/unhide, for one device or a selection. */
  const setFlags = async (targets, changes) => {
    if (!allMatching && targets.length === 0) return
    setFlagging(true)
    try {
      const res = await api.post('/devices/bulk-flags', allMatching
        ? { filters: actionFilters, ...changes }
        : { device_ids: targets.map((d) => d.id), ...changes })
      const byId = new Map(res.data.map((d) => [d.id, d]))
      setDevices((ds) => ds.map((d) => (byId.has(d.id) ? { ...d, ...byId.get(d.id) } : d)))
      const n = allMatching ? total : targets.length
      const what = n === 1 && !allMatching
        ? (targets[0].display_name || targets[0].hostname || targets[0].ip_address)
        : `${n.toLocaleString()} devices`
      const msg = changes.is_hidden === true ? [`Hidden ${what}`, 'Find them under More › Hidden IPs. They are still monitored.']
        : changes.is_hidden === false ? [`${n === 1 ? 'Unhid' : 'Unhid'} ${what}`, 'Back in the Inventory lists.']
          : changes.is_critical ? [`Marked ${what} as critical infrastructure`, undefined]
            : [`Removed the critical mark from ${what}`, undefined]
      toast.success(msg[0], msg[1])
       // Rows that just left this tab must not stay selected out of sight.
       if ('is_hidden' in changes || allMatching) {
         setSelectedIds(new Set())
         setAllMatching(false)
       }
       loadAll()
    } catch (err) {
      toast.error('Could not update these devices', friendlyError(err))
    } finally {
      setFlagging(false)
    }
  }

  const flagItems = (d) => (canFlag ? [
    d.is_critical
      ? { label: 'Remove critical mark', icon: ShieldOff, onSelect: () => setFlags([d], { is_critical: false }), separatorBefore: true }
      : { label: 'Mark as critical', icon: ShieldAlert, onSelect: () => setFlags([d], { is_critical: true }), separatorBefore: true },
    d.is_hidden
      ? { label: 'Unhide IP', icon: Eye, onSelect: () => setFlags([d], { is_hidden: false }) }
      : { label: 'Hide IP', icon: EyeOff, onSelect: () => setFlags([d], { is_hidden: true }) },
  ] : [])

  const startRename = (d) => {
    setRenameError('')
    setNewName(d.display_name || '')
    setRenaming(d)
  }

  const saveName = async (e) => {
    e.preventDefault()
    setRenameSaving(true)
    setRenameError('')
    try {
      const { data } = await api.put(`/devices/${renaming.id}`, { display_name: newName })
      setDevices((prev) => prev.map((x) => (x.id === data.id ? { ...x, display_name: data.display_name } : x)))
      toast.success('Name saved', data.display_name
        ? `${data.ip_address} is now named ${data.display_name}.`
        : `${data.ip_address} uses its reported hostname again.`)
      setRenaming(null)
    } catch (err) {
      setRenameError(friendlyError(err, 'The name could not be saved.'))
    } finally {
      setRenameSaving(false)
    }
  }
  const colSpan = COLUMNS.length + cfColumns.length + 3

  /* Hoisted so List and Grid render the identical empty state rather than each
     keeping its own copy. Output is unchanged from the previous inline JSX. */
  const emptyState = devices.length === 0 ? (!canAdd ? (
    <EmptyState
      icon={Server}
      title="No devices in inventory"
      description="This account has no devices to review yet."
    />
  ) : (
    <EmptyState
      icon={Server}
      title="No devices in inventory"
      description="Add a device manually, or run a discovery scan to populate the inventory automatically."
      action={
        <div className="flex gap-2">
          <Button variant="primary" size="sm" icon={Plus} onClick={() => setShowModal(true)}>
            Add device
          </Button>
          <Button size="sm" onClick={() => navigate('/discovery')}>Run discovery</Button>
        </div>
      }
    />
  )) : (
    <EmptyState
      icon={Server}
      title="No devices match the current filters"
      description="Adjust or clear the active filters to see more assets."
      action={<Button size="sm" onClick={clearFilters}>Clear filters</Button>}
    />
  )

  return (
    <>
      <div className="anim-fade-up flex flex-col flex-1 min-h-0">
        <PageHeader
          title="Inventory"
          subtitle="Monitor and manage discovered network assets"
          actions={
            <>
              <Button icon={Download} onClick={exportCsv} loading={exporting} title="Export the filtered list as CSV">
                Export CSV
              </Button>
              {(user?.role === 'admin' || (user?.role === 'operator' && !user?.restricted) || customFields.length > 0) && (
                <Button icon={SlidersHorizontal} onClick={() => setShowFields(true)}>
                  Custom fields
                </Button>
              )}
              <Button icon={RefreshCw} onClick={() => forceScan([], { all: true })} loading={scanAllLoading}>
                {scanAllLoading ? 'Scanning all…' : 'Scan all'}
              </Button>
              {canAdd && !user?.restricted && (
                <Button variant="primary" icon={Plus} onClick={() => setShowModal(true)}>
                  Add device
                </Button>
              )}
            </>
          }
        />

        <TableToolbar className="inv-toolbar">
          <SearchInput
            value={searchDraft}
            onChange={setSearchDraft}
            onSearch={(q) => { setSearchDraft(q.trim()); setGlobalSearch(q.trim()) }}
            onClear={() => { setSearchDraft(''); setGlobalSearch('') }}
            placeholder="Search IP, name, vendor, model, credential…"
            className="flex-1 min-w-[240px] max-w-md"
          />

          <GroupSelect groups={groups} value={groupFilter} onChange={setGroupFilter} hideWhenEmpty />

          <StatusTabs value={statusFilter} onChange={setStatusFilter} counts={statusCounts} />

          <span className="flex items-center gap-1.5">
            <select
              className="ui-select"
              aria-label="Lifecycle filter"
              value={lifeKind || ''}
              onChange={(e) => setLifecycle(e.target.value)}
              style={{ height: 'var(--ctl-h-sm)', fontSize: 12, width: 'auto', paddingRight: 28 }}
            >
              {LIFECYCLE_FILTERS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
            </select>
            {lifeKind?.endsWith('_within') && (
              <input
                type="number"
                min={0}
                max={3650}
                className="ui-input"
                aria-label="Days"
                value={lifeDays}
                onChange={(e) => setLifecycle(lifeKind, e.target.value)}
                style={{ height: 'var(--ctl-h-sm)', fontSize: 12, width: 76 }}
              />
            )}
          </span>

          {/* Column filters live in the table head, so the control only makes
              sense in List. The filters themselves stay applied in both views
              and Clear stays visible, so they remain discoverable either way. */}
          {view === 'list' && (
            <Button
              size="sm"
              icon={Filter}
              onClick={() => setShowColumnFilters((v) => !v)}
              aria-pressed={showColumnFilters}
              style={showColumnFilters
                ? { background: 'var(--accent-dim)', borderColor: 'var(--accent)', color: 'var(--accent-text)' }
                : undefined}
            >
              Column filters
            </Button>
          )}

          {/* Grid has no sortable headers, so sorting gets an explicit control
              writing to the same sortKey/sortDir the table headers use. */}
          {view === 'grid' && (
            <span className="flex items-center gap-1.5">
              <label className="ui-meta" htmlFor="inv-sort">Sort</label>
              <select
                id="inv-sort"
                className="ui-select"
                value={sortKey}
                onChange={(e) => setSortKey(e.target.value)}
                style={{ height: 'var(--ctl-h-sm)', fontSize: 12, width: 'auto', paddingRight: 28 }}
              >
                {[...COLUMNS, ...cfColumns].map((c) => (
                  <option key={c.key} value={c.key}>{c.label}</option>
                ))}
              </select>
              <Button
                size="sm"
                variant="ghost"
                icon={sortDir === 'asc' ? ChevronUp : ChevronDown}
                onClick={() => setSortDir(sortDir === 'asc' ? 'desc' : 'asc')}
                aria-label={sortDir === 'asc' ? 'Sort ascending' : 'Sort descending'}
                title={sortDir === 'asc' ? 'Ascending' : 'Descending'}
              />
            </span>
          )}

          {/* The table's header checkbox is unavailable in Grid. */}
          {view === 'grid' && devices.length > 0 && (
            <label className="flex items-center gap-1.5 ui-meta" style={{ cursor: 'pointer' }}>
              <input
                type="checkbox"
                className="ui-check"
                checked={allMatching}
                onChange={toggleSelectAll}
                aria-label="Select all devices"
              />
              Select all
            </label>
          )}

          {hasFilters && (
            <Button size="sm" variant="ghost" icon={X} onClick={clearFilters}>Clear</Button>
          )}

          <div className="flex flex-wrap items-center justify-end gap-2 ml-auto">
            {selectedCount > 0 && (
              <>
                <span className="ui-meta ui-num">
                  {selectedCount.toLocaleString()} selected
                  {hiddenSelectedCount > 0 && ` · ${hiddenSelectedCount} hidden by filters`}
                </span>
                <Button
                  size="sm"
                  icon={ScanLine}
                  loading={scanningIds.size > 0}
                  disabled={selectedCount === 0}
                  onClick={() => forceScan(visibleSelected.map((d) => d.id))}
                  style={{ background: 'var(--accent-dim)', borderColor: 'var(--accent)', color: 'var(--accent-text)' }}
                >
                  Scan selected
                </Button>
                {canFlag && (
                  <ActionMenu
                    label="Mark the selected devices"
                    align="right"
                    triggerClassName="ui-btn ui-btn-secondary ui-btn-sm"
                    triggerProps={{ disabled: selectedCount === 0 || flagging }}
                    trigger={<><ShieldAlert size={14} aria-hidden="true" />Mark as<ChevronDown size={13} aria-hidden="true" /></>}
                    items={[
                      { key: 'crit', label: 'Critical infrastructure', icon: ShieldAlert, onSelect: () => setFlags(visibleSelected, { is_critical: true }) },
                      { key: 'uncrit', label: 'Not critical', icon: ShieldOff, onSelect: () => setFlags(visibleSelected, { is_critical: false }) },
                      statusFilter === 'hidden'
                        ? { key: 'unhide', label: 'Unhide', icon: Eye, onSelect: () => setFlags(visibleSelected, { is_hidden: false }), separatorBefore: true }
                        : { key: 'hide', label: 'Hidden', icon: EyeOff, onSelect: () => setFlags(visibleSelected, { is_hidden: true }), separatorBefore: true },
                    ]}
                  />
                )}
                {canFlag && !allMatching && (
                  <ActionMenu
                    label="Set polling for the selected devices"
                    align="right"
                    triggerClassName="ui-btn ui-btn-secondary ui-btn-sm"
                    triggerProps={{ disabled: visibleSelected.length === 0 }}
                    trigger={<><Timer size={14} aria-hidden="true" />Apply polling<ChevronDown size={13} aria-hidden="true" /></>}
                    items={[
                      { key: 'all', label: 'All components', onSelect: () => setBulkPolling('all') },
                      ...POLL_COMPONENTS.map((c, i) => ({
                        key: c.key, label: c.label, separatorBefore: i === 0,
                        onSelect: () => setBulkPolling(c.key),
                      })),
                    ]}
                  />
                )}
                {canDelete && (
                  <Button
                    size="sm"
                    variant="danger"
                    icon={Trash2}
                    disabled={selectedCount === 0 || deleting}
                    onClick={() => setConfirmBulkDelete(true)}
                  >
                    Delete selected
                  </Button>
                )}
                <Button size="sm" variant="ghost" onClick={() => setSelectedIds(new Set())}>
                  Deselect
                </Button>
              </>
            )}

            <SegmentedControl
              ariaLabel="Inventory view"
              value={view}
              onChange={changeView}
              items={[
                { key: 'list', label: 'List', icon: List },
                { key: 'grid', label: 'Grid', icon: LayoutGrid },
                { key: 'virt', label: 'Virtualization', icon: Boxes },
              ]}
            />
          </div>
        </TableToolbar>

        {/* Said once, here, rather than implied by the tab name. "Inactive"
            is a statement about silence, not about DHCP: nothing in this
            system knows whether an address is actually unallocated. */}
        {statusFilter === 'inactive' && !loading && (
          <Callout tone="info" className="mb-3">
            Addresses that have not answered a poll for more than 12 hours.
            They are left out of All IPs, Online and Offline, and return on
            their own the moment one of them responds again.
          </Callout>
        )}
        {statusFilter === 'hidden' && !loading && (
          <Callout tone="info" className="mb-3">
            Addresses someone chose to hide. They are left out of every other
            list here but are still monitored and still raise alerts.
            {canFlag && ' Select them and use Mark as › Unhide to bring them back.'}
          </Callout>
        )}

        <TableContainer
          attached
          fill
          scrollRef={scrollRef}
          /* Passed as `footer`, not as a child: children live inside the
             scrolling region, so a footer there only surfaces after scrolling
             to the end of 1024 rows. */
          footer={
            <TableFooter
              left={loading
                ? 'Loading…'
                : `Showing ${devices.length.toLocaleString()} of ${total.toLocaleString()} device${total !== 1 ? 's' : ''}${loadingMore ? ' · loading more…' : ''}`}
              right={`Sorted by ${[...COLUMNS, ...cfColumns].find((c) => c.key === sortKey)?.label ?? sortKey} · ${sortDir === 'asc' ? 'ascending' : 'descending'}`}
            />
          }
        >
          {view === 'virt' ? (
            <InventoryVirt />
          ) : loading ? (
            <TableSkeleton rows={8} columns={7} />
          ) : loadError ? (
            <ErrorState
              title="Unable to load inventory"
              description="The device list could not be retrieved. Please retry."
              onRetry={loadAll}
            />
          ) : view === 'grid' ? (
            /* Same filtered/sorted collection, same handlers — Grid is purely
               another way to draw it. */
            devices.length === 0 ? emptyState : (
              <VirtualDeviceGrid
                devices={filtered}
                statusOf={statusOf}
                selectedIds={selectedIds}
                scanningIds={scanningIds}
                scanAllLoading={scanAllLoading}
                scanResults={scanResults}
                onToggleSelect={toggleSelect}
                onScan={(id) => forceScan([id])}
                onOpen={(id) => navigate(`/inventory/${id}`)}
                onOpenWebUi={openWebUi}
                onDelete={setConfirmDelete}
                onRename={canRename ? startRename : undefined}
                menuExtras={flagItems}
              />
            )
          ) : (
            <table className="ui-table">
              <thead ref={headRef}>
                <tr>
                  <th style={{ width: 40 }} scope="col">
                    <input
                      type="checkbox"
                      className="ui-check"
                      checked={allMatching}
                      onChange={toggleSelectAll}
                      aria-label="Select all devices"
                    />
                  </th>
                  {COLUMNS.map((col) => (
                    <SortHeader
                      key={col.key}
                      label={col.label}
                      columnKey={col.key}
                      sortKey={sortKey}
                      sortDir={sortDir}
                      onSort={toggleSort}
                    />
                  ))}
                  {cfColumns.map((col) => (
                    <SortHeader
                      key={col.key}
                      label={col.label}
                      columnKey={col.key}
                      sortKey={sortKey}
                      sortDir={sortDir}
                      onSort={toggleSort}
                    />
                  ))}
                  <th scope="col">Credentials</th>
                  <th className="ui-cell-actions" scope="col">Actions</th>
                </tr>
                {showColumnFilters && (
                  <tr className="ui-filter-row">
                    <th />
                    {COLUMNS.map((col) => (
                      <th key={col.key}>
                        {col.filterable ? (
                          <input
                            type="text"
                            value={columnFilters[col.key] || ''}
                            onChange={(e) => setColFilter(col.key, e.target.value)}
                            placeholder={`Filter ${col.label.toLowerCase()}`}
                            aria-label={`Filter by ${col.label}`}
                            className="ui-input"
                            style={{ height: 28, fontSize: 12 }}
                          />
                        ) : (
                          <span className="ui-meta" style={{ textTransform: 'none', letterSpacing: 0 }}>
                            {col.key === 'status' ? 'Use status tabs' : ''}
                          </span>
                        )}
                      </th>
                    ))}
                    {cfColumns.map((col) => (
                      <th key={col.key}>
                        <input
                          type="text"
                          value={columnFilters[col.key] || ''}
                          onChange={(e) => setColFilter(col.key, e.target.value)}
                          placeholder={`Filter ${col.label.toLowerCase()}`}
                          aria-label={`Filter by ${col.label}`}
                          className="ui-input"
                          style={{ height: 28, fontSize: 12 }}
                        />
                      </th>
                    ))}
                    <th />
                    <th className="ui-cell-actions">
                      <button
                        type="button"
                        onClick={clearFilters}
                        className="text-[11.5px] font-medium"
                        style={{ color: 'var(--accent-text)', background: 'none', border: 0, cursor: 'pointer' }}
                      >
                        Clear all
                      </button>
                    </th>
                  </tr>
                )}
              </thead>
              <tbody>
                {devices.length === 0 ? (
                  <tr>
                    <td colSpan={colSpan} style={{ height: 'auto' }}>
                      {emptyState}
                    </td>
                  </tr>
                ) : (
                  <>
                    {virtualRows.length > 0 && (
                      <tr
                        aria-hidden="true"
                        style={{ height: Math.max(0, virtualRows[0].start - headHeight) }}
                      >
                        <td colSpan={colSpan} style={{ padding: 0, border: 0, height: 0 }} />
                      </tr>
                    )}
                    {virtualRows.map((vr) => {
                      const d = devices[vr.index]
                      const status = statusOf(d)
                      const isScanning = scanningIds.has(d.id)
                      const isSelected = selectedIds.has(d.id)
                      const scanResult = scanResults[d.id]
                      return (
                        <tr
                          key={d.id}
                          data-selected={isSelected || undefined}
                          onClick={() => navigate(`/inventory/${d.id}`)}
                          style={{ cursor: 'pointer', height: ROW_HEIGHT }}
                        >
                          <td onClick={(e) => e.stopPropagation()}>
                            <input
                              type="checkbox"
                              className="ui-check"
                              checked={isSelected}
                              onChange={() => toggleSelect(d.id)}
                              aria-label={`Select ${deviceName(d)}`}
                            />
                          </td>
                          <td className="ui-cell-primary ui-cell-mono" onClick={(e) => e.stopPropagation()}>
                            <Link
                              to={`/inventory/${d.id}`}
                              title="Open device"
                              className="hover:underline"
                              style={{ color: 'var(--accent-text)' }}
                            >
                              {d.ip_address}
                            </Link>
                            {d.is_critical && (
                              <span className="inv-critical" title="Critical infrastructure">
                                <ShieldAlert size={13} aria-label="Critical infrastructure" />
                              </span>
                            )}
                          </td>
                          <td title={d.display_name && d.hostname ? `Reported hostname: ${d.hostname}` : undefined}><Value>{d.display_name || d.hostname}</Value></td>
                          <td><Value>{d.vendor}</Value></td>
                          <td title={d.model ? undefined : 'No ENTITY-MIB or vendor model object on this agent'}>
                            <Value fallback="Not reported">{d.model}</Value>
                          </td>
                          <td>
                            <Value fallback="Unclassified">{deviceTypeLabel(d.device_type)}</Value>
                          </td>
                          <td><UptimeCell row={d.uptime} status={status} /></td>
                          <td style={{ maxWidth: 200 }}>
                            {status === 'up'
                              ? (d.os_info
                                ? <span className="block truncate font-mono text-[11.5px]" title={d.os_info}>{d.os_info}</span>
                                : <span style={{ color: 'var(--text-muted)' }}>Pending poll</span>)
                              : <Value>{null}</Value>}
                          </td>
                          <td>
                            <span className="inline-flex items-center gap-1 flex-wrap">
                              <StatusBadge status={status || 'unknown'} />
                              <MaintenanceBadge deviceId={d.id} compact />
                            </span>
                          </td>
                          <td>
                            <StatusBadge status={d.snmp_status === 'on' ? 'on' : 'off'} dot={false} />
                          </td>
                          <td className="ui-cell-mono text-[11.5px]"><Value>{d.serial_number}</Value></td>
                          <td><LifeDate value={d.end_of_sale} /></td>
                          <td><LifeDate value={d.last_day_of_support} support /></td>
                          {cfColumns.map((col) => (
                            <td key={col.key} style={{ maxWidth: 180 }}>
                              <span className="block truncate" title={customValue(d.custom_fields?.[col.fieldKey]) || undefined}>
                                <Value>{customValue(d.custom_fields?.[col.fieldKey])}</Value>
                              </span>
                            </td>
                          ))}
                          <td>
                            {d.credential_names?.length
                              ? (
                                <span className="flex flex-wrap gap-1">
                                  {d.credential_names.slice(0, 2).map((name) => <Tag key={name}>{name}</Tag>)}
                                  {d.credential_names.length > 2 && <Tag>+{d.credential_names.length - 2}</Tag>}
                                </span>
                              )
                              : <Value>{null}</Value>}
                          </td>
                          <td className="ui-cell-actions" onClick={(e) => e.stopPropagation()}>
                            <span className="inline-flex items-center gap-1 justify-end">
                              <Button
                                size="sm"
                                variant="ghost"
                                icon={ScanLine}
                                loading={isScanning}
                                disabled={scanAllLoading}
                                onClick={() => forceScan([d.id])}
                                title="Force scan this device"
                                style={scanResult
                                  ? { color: scanResult.status === 'up' ? 'var(--success)' : 'var(--danger)' }
                                  : undefined}
                              >
                                Scan
                              </Button>
                              <span className="ui-row-action">
                                <ActionMenu
                                  label={`Actions for ${deviceName(d)}`}
                                  items={[
                                    {
                                      label: 'Open device',
                                      icon: ExternalLink,
                                      onSelect: () => navigate(`/inventory/${d.id}`),
                                    },
                                    {
                                      label: 'Open web UI',
                                      icon: Globe,
                                      onSelect: () => openWebUi(d.id),
                                    },
                                    ...(canRename ? [{
                                      label: 'Edit device name',
                                      icon: Pencil,
                                      onSelect: () => startRename(d),
                                    }] : []),
                                    ...flagItems(d),
                                    {
                                      label: 'Delete device',
                                      icon: Trash2,
                                      danger: true,
                                      separatorBefore: true,
                                      onSelect: () => setConfirmDelete(d),
                                    },
                                  ]}
                                />
                              </span>
                            </span>
                          </td>
                        </tr>
                      )
                    })}
                    {virtualRows.length > 0 && (
                      <tr
                        aria-hidden="true"
                        style={{ height: Math.max(0, (devices.length - virtualRows[virtualRows.length - 1].index - 1) * ROW_HEIGHT) }}
                      >
                        <td colSpan={colSpan} style={{ padding: 0, border: 0, height: 0 }} />
                      </tr>
                    )}
                  </>
                )}
              </tbody>
            </table>
          )}
        </TableContainer>
      </div>

      <CustomFieldsModal
        open={showFields}
        onClose={() => setShowFields(false)}
        onChanged={() => { loadCustomFields(); setRequest((r) => ({ offset: 0, nonce: r.nonce + 1 })) }}
        canEdit={user?.role === 'admin'}
        canImport={user?.role === 'admin' || user?.role === 'operator'}
      />

      {/* Add device */}
      <Modal
        open={showModal}
        onClose={() => { setShowModal(false); setFormError('') }}
        title="Add device"
        description="Register an asset so the poller can begin monitoring it."
        icon={Server}
        footer={
          <>
            <Button variant="ghost" onClick={() => setShowModal(false)}>Cancel</Button>
            <Button variant="primary" onClick={handleAdd} loading={saving}>Add device</Button>
          </>
        }
      >
        <form onSubmit={handleAdd} className="space-y-4">
          {formError && <Callout tone="danger">{formError}</Callout>}

          <TextField
            label="IP address"
            required
            value={form.ip_address}
            onChange={(e) => setForm({ ...form, ip_address: e.target.value })}
            placeholder="192.168.1.1"
            help="IPv4 address the poller will use to reach the device."
          />
          <TextField
            label="Hostname"
            value={form.hostname}
            onChange={(e) => setForm({ ...form, hostname: e.target.value })}
            placeholder="core-switch-01"
          />
          <div className="grid grid-cols-2 gap-3">
            <TextField
              label="Vendor"
              value={form.vendor}
              onChange={(e) => setForm({ ...form, vendor: e.target.value })}
              placeholder="Cisco"
            />
            <TextField
              label="Model"
              value={form.model}
              onChange={(e) => setForm({ ...form, model: e.target.value })}
              placeholder="C9300"
            />
          </div>
          <SelectField
            label="Credential profiles"
            multiple
            value={form.credential_ids.map(String)}
            onChange={(e) => setForm({
              ...form,
              credential_ids: Array.from(e.target.selectedOptions, (o) => Number(o.value)),
            })}
            help="Hold Ctrl or Cmd to attach more than one profile. Secrets stay encrypted on the server."
          >
            {credentials.map((c) => (
              <option key={c.id} value={c.id}>{c.name} ({c.type})</option>
            ))}
          </SelectField>
          <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
        </form>
      </Modal>

      <ConfirmDialog
        open={Boolean(confirmDelete)}
        onClose={() => setConfirmDelete(null)}
        onConfirm={handleDelete}
        loading={deleting}
        icon={Trash2}
        title="Delete device"
        confirmLabel="Delete device"
        message={
          confirmDelete
            ? `${deviceName(confirmDelete)} will be removed from inventory along with its monitoring history. This cannot be undone.`
            : ''
        }
      />

      {renaming && (
        <Modal
          open
          onClose={() => { if (!renameSaving) setRenaming(null) }}
          title={`Edit name of ${renaming.ip_address}`}
          description="The name appears across the application, including groups and the topology. The IP address and reported hostname do not change."
          size="sm"
          footer={(
            <>
              <Button variant="ghost" onClick={() => setRenaming(null)} disabled={renameSaving}>Cancel</Button>
              <Button variant="primary" type="submit" form="inventory-rename-form" loading={renameSaving}>Save name</Button>
            </>
          )}
        >
          <form id="inventory-rename-form" className="space-y-3" onSubmit={saveName}>
            <TextField
              label="Device name"
              maxLength={255}
              autoFocus
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder={renaming.hostname || renaming.ip_address}
              help={renaming.hostname
                ? `Leave empty to go back to the reported hostname, ${renaming.hostname}.`
                : 'Leave empty to remove the name.'}
              error={renameError || undefined}
            />
          </form>
        </Modal>
      )}

      <ConfirmDialog
        open={confirmBulkDelete}
        onClose={() => { if (!deleting) setConfirmBulkDelete(false) }}
        onConfirm={handleBulkDelete}
        loading={deleting}
        icon={Trash2}
        title={`Delete ${selectedCount.toLocaleString()} device${selectedCount !== 1 ? 's' : ''}?`}
        confirmLabel={deleteProgress
          ? `Deleting ${deleteProgress.done.toLocaleString()} of ${deleteProgress.total.toLocaleString()}…`
          : `Delete ${selectedCount.toLocaleString()} device${selectedCount !== 1 ? 's' : ''}`}
        confirmText={selectedCount >= BULK_TYPE_TO_CONFIRM ? 'DELETE' : undefined}
        message={`${namePreview(visibleSelected)} will be removed from inventory along with their monitoring history. This cannot be undone.`}
      />
      {bulkPolling && (
        <BulkPollingDialog
          deviceIds={visibleSelected.map((d) => d.id)}
          component={bulkPolling}
          onClose={() => setBulkPolling(null)}
        />
      )}
    </>
  )
}

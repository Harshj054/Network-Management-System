import { isAuditor } from '../utils/access'
import { useAuth } from '../context/AuthContext'
import GroupSelect from '../components/subnets/GroupSelect'
import useGroupScope from '../components/subnets/useGroupScope'
import { deviceName } from '../utils/device'
import { useState, useEffect, useMemo, useCallback } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import api from '../api'
import { useRealtime } from '../context/RealtimeContext'
import {
  Plus, Server, Filter, ScanLine, RefreshCw, Trash2, ExternalLink, X,
  List, LayoutGrid, ChevronUp, ChevronDown,
} from 'lucide-react'
import DeviceGrid from '../components/inventory/DeviceGrid'
import { deviceTypeLabel } from '../components/topology/deviceTypes'
import UptimeCell from '../components/inventory/UptimeCell'
import {
  PageHeader, Button, SearchInput, SegmentedControl, StatusBadge, Tag,
  TableContainer, TableToolbar, TableFooter, SortHeader, Value,
  EmptyState, ErrorState, Callout, TableSkeleton, Modal, ConfirmDialog,
  ActionMenu, TextField, SelectField, useToast, friendlyError,
} from '../components/ui'

// Deleting at least this many devices asks for DELETE to be typed.
const BULK_TYPE_TO_CONFIRM = 10

function namePreview(devices, shown = 3) {
  const names = devices.slice(0, shown).map(deviceName)
  const rest = devices.length - names.length
  return rest > 0 ? `${names.join(', ')} and ${rest} more` : names.join(', ')
}

const VIEW_KEY = 'nms_inventory_view'

const EMPTY_FORM = { ip_address: '', hostname: '', vendor: '', model: '', credential_ids: [] }
const EMPTY_COL_FILTERS = { ip_address: '', hostname: '', vendor: '', model: '', device_type: '', os_info: '' }

/* How long an address must have been unreachable before the inventory stops
   counting it as part of the active estate. Twelve hours spans an overnight
   maintenance window, so a host rebooted at 2am is still Offline in the
   morning rather than having quietly dropped out of the list. */
const INACTIVE_AFTER_SECONDS = 12 * 3600

/* Which of the three lists an address belongs in. Derived on every render
   rather than stored, so nothing has to be migrated when the threshold
   changes and no background job can leave a row mislabelled.

   `status` is what the list was fetched with; `_status` is the live value
   from the websocket. When they disagree the transition happened after the
   fetch, which means the stored state_since still describes the *previous*
   period — the device has been down for seconds, not hours, and belongs in
   Offline however old that timestamp looks.

   A device with no state_since at all is left in Offline: we know it is not
   answering, but nothing on record says for how long, and promoting it to
   Inactive would assert twelve hours of silence we never measured. */
function bucketFor(device, loadedAt) {
  if (device._status === 'up') return 'up'
  if (device._status !== 'down') return 'inactive'   // unknown / never probed
  if (device.status !== 'down') return 'down'        // flipped live, just now
  if (!device.state_since || !loadedAt) return 'down'
  const seconds = (loadedAt - new Date(device.state_since).getTime()) / 1000
  return seconds >= INACTIVE_AFTER_SECONDS ? 'inactive' : 'down'
}

/* The Name column shows an administrator's display name ahead of the reported
   hostname, so it has to filter and sort on what it shows. */
const columnValue = (d, key) => (
  key === 'hostname' ? (d.display_name || d.hostname || '') : (d[key] || '')
)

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
]

export default function Inventory() {
  const { user } = useAuth()
  const { groups, value: groupFilter, setValue: setGroupFilter, scopeIds } = useGroupScope('nms_inventory_group')
  const [devices, setDevices] = useState([])
  const [credentials, setCredentials] = useState([])
  const [showModal, setShowModal] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [formError, setFormError] = useState('')
  const [saving, setSaving] = useState(false)
  const [loadError, setLoadError] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(null)
  const [deleting, setDeleting] = useState(false)
  const [confirmBulkDelete, setConfirmBulkDelete] = useState(false)
  const { deviceStatuses } = useRealtime()
  const navigate = useNavigate()
  const toast = useToast()
  const [loading, setLoading] = useState(true)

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
  const [view, setView] = useState(() => localStorage.getItem(VIEW_KEY) || 'list')

  const [selectedIds, setSelectedIds] = useState(new Set())
  const [scanningIds, setScanningIds] = useState(new Set())
  const [scanAllLoading, setScanAllLoading] = useState(false)
  const [scanResults, setScanResults] = useState({})

  const [uptimes, setUptimes] = useState({})
  /* The clock is read once per fetch and kept in state, because the bucket
     each device falls into is computed during render and reading Date.now()
     there would make the list impure — re-sorting on a filter keystroke
     could silently move a row between tabs. */
  const [loadedAt, setLoadedAt] = useState(null)

  const loadDevices = () => api.get('/devices').then((r) => {
    setDevices(r.data)
    setLoadedAt(Date.now())
    setLoadError(false)
  })
  // Auditors are refused this, and each refusal is an audit event.
  const loadCredentials = () => (isAuditor(user)
    ? Promise.resolve()
    : api.get('/credentials').then((r) => setCredentials(r.data)).catch(() => {}))
  /* Its own request rather than widened onto /devices: sysUpTime lives in
     the metrics table, and joining it per row would put a metrics scan
     behind the plain device list. Failure leaves the column empty rather
     than blocking the inventory. */
  const loadUptimes = () => api.get('/devices/uptime/all')
    .then((r) => {
      /* The elapsed time is resolved here, not in the cell: reading the
         clock during render makes the component impure, and the list is
         re-rendered on every filter keystroke while the value only moves
         when the data is refetched. */
      const now = Date.now()
      setUptimes(Object.fromEntries(r.data.map((u) => [u.id, {
        ...u,
        state_seconds: u.state_since
          ? (now - new Date(u.state_since).getTime()) / 1000
          : null,
      }])))
    })
    .catch(() => {})

  const loadAll = useCallback(() => {
    setLoading(true)
    Promise.all([
      loadDevices().catch(() => setLoadError(true)),
      loadCredentials(),
      loadUptimes(),
    ]).finally(() => setLoading(false))
  }, [])

  useEffect(() => { loadAll() }, [loadAll])

  /* Re-reads the clock so an address that crosses the twelve-hour mark moves
     to Inactive on its own, rather than waiting for somebody to reload the
     page. No request is involved: state_since does not change while a device
     stays down, so a fresher `now` is the only input the bucket needs. Five
     minutes is well inside the resolution anyone reads a 12-hour figure at. */
  useEffect(() => {
    const t = setInterval(() => setLoadedAt(Date.now()), 5 * 60_000)
    return () => clearInterval(t)
  }, [])

  const handleAdd = async (e) => {
    e.preventDefault()
    setFormError('')
    setSaving(true)
    try {
      await api.post('/devices', form)
      setShowModal(false)
      setForm(EMPTY_FORM)
      loadDevices()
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
      loadDevices()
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

  const applyResults = useCallback((results) => {
    setScanResults((prev) => {
      const next = { ...prev }
      for (const r of results) next[r.device_id] = r
      return next
    })
    loadDevices()
  }, [])

  const forceScan = useCallback(async (deviceIds, opts = {}) => {
    const ids = deviceIds
    if (!opts.all) ids.forEach((id) => setScanningIds((s) => new Set([...s, id])))
    else setScanAllLoading(true)
    try {
      const res = await api.post('/devices/rescan', opts.all ? { all: true } : { device_ids: ids })
      applyResults(res.data)
      const up = res.data.filter((r) => r.status === 'up').length
      toast.success(
        opts.all ? 'Scan complete' : `Scanned ${ids.length} device${ids.length !== 1 ? 's' : ''}`,
        `${up} of ${res.data.length} responded.`
      )
    } catch (err) {
      toast.error('Scan failed', friendlyError(err, 'The scan could not be started.'))
    } finally {
      if (!opts.all) ids.forEach((id) => setScanningIds((s) => { const n = new Set(s); n.delete(id); return n }))
      else setScanAllLoading(false)
    }
  }, [applyResults, toast])

  const toggleSelect = (id) => setSelectedIds((s) => {
    const n = new Set(s)
    if (n.has(id)) n.delete(id); else n.add(id)
    return n
  })

  const filtered = useMemo(() => {
    let list = (scopeIds ? devices.filter((d) => scopeIds.has(d.id)) : devices).map((d) => {
      const row = { ...d, _status: deviceStatuses[d.id] || d.status }
      row._bucket = bucketFor(row, loadedAt)
      return row
    })
    /* "All" is the active estate — online plus recently offline — not every
       row in the table. Addresses that have been silent past the threshold
       are reachable only through their own tab, which is the whole point of
       separating them: they would otherwise be 211 permanent rows of noise
       in the list an operator works from. */
    list = statusFilter === 'all'
      ? list.filter((d) => d._bucket !== 'inactive')
      : list.filter((d) => d._bucket === statusFilter)
    if (globalSearch.trim()) {
      const q = globalSearch.toLowerCase()
      list = list.filter((d) =>
        d.ip_address.toLowerCase().includes(q) ||
        (d.display_name || '').toLowerCase().includes(q) ||
        (d.hostname || '').toLowerCase().includes(q) ||
        (d.vendor || '').toLowerCase().includes(q) ||
        (d.model || '').toLowerCase().includes(q) ||
        (d.os_info || '').toLowerCase().includes(q) ||
        (d.device_type || '').toLowerCase().includes(q) ||
        d.credentials?.some((c) => c.name.toLowerCase().includes(q))
      )
    }
    for (const [key, val] of Object.entries(columnFilters)) {
      if (val.trim()) {
        const q = val.toLowerCase()
        list = list.filter((d) => columnValue(d, key).toLowerCase().includes(q))
      }
    }
    list.sort((a, b) => {
      let va = columnValue(a, sortKey), vb = columnValue(b, sortKey)
      if (sortKey === 'status') { va = a._status; vb = b._status }
      if (typeof va === 'string') va = va.toLowerCase()
      if (typeof vb === 'string') vb = vb.toLowerCase()
      if (va < vb) return sortDir === 'asc' ? -1 : 1
      if (va > vb) return sortDir === 'asc' ? 1 : -1
      return 0
    })
    return list
  }, [devices, scopeIds, deviceStatuses, loadedAt, globalSearch, statusFilter, columnFilters, sortKey, sortDir])

  /* Bulk actions apply only to selected devices the current filters show, so
     nothing hidden off-screen is deleted or scanned by accident. */
  const visibleSelected = useMemo(
    () => filtered.filter((d) => selectedIds.has(d.id)),
    [filtered, selectedIds],
  )
  const hiddenSelectedCount = selectedIds.size - visibleSelected.length

  const handleBulkDelete = async () => {
    const targets = visibleSelected
    if (targets.length === 0) return
    setDeleting(true)
    try {
      const res = await api.post('/devices/bulk-delete', { device_ids: targets.map((d) => d.id) })
      const n = res.data.deleted
      toast.success(
        `${n} device${n !== 1 ? 's' : ''} deleted`,
        'They were removed from inventory along with their monitoring history.',
      )
      setSelectedIds(new Set())
      setConfirmBulkDelete(false)
      loadDevices()
    } catch (err) {
      toast.error('Unable to delete devices', friendlyError(err))
    } finally {
      setDeleting(false)
    }
  }

  const toggleSelectAll = () => {
    if (selectedIds.size === filtered.length) setSelectedIds(new Set())
    else setSelectedIds(new Set(filtered.map((d) => d.id)))
  }

  const statusCounts = useMemo(() => {
    const counts = { up: 0, down: 0, inactive: 0 }
    for (const d of devices) {
      if (scopeIds && !scopeIds.has(d.id)) continue
      counts[bucketFor({ ...d, _status: deviceStatuses[d.id] || d.status }, loadedAt)] += 1
    }
    // "All" is online + offline, matching what that tab actually lists.
    return { ...counts, all: counts.up + counts.down }
  }, [scopeIds, devices, deviceStatuses, loadedAt])

  const hasFilters = Boolean(globalSearch.trim()) ||
    statusFilter !== 'all' ||
    Object.values(columnFilters).some((v) => v.trim())

  const clearFilters = () => {
    setColumnFilters(EMPTY_COL_FILTERS)
    setGlobalSearch('')
    setSearchDraft('')
    setStatusFilter('all')
  }

  /* An auditor scans and deletes, but the server refuses it adding devices or
     running discovery, and logs every refusal. */
  const canAdd = !isAuditor(user)
  // The same roles the server allows to delete devices.
  const canDelete = user?.role === 'admin' || user?.role === 'auditor'
  const colSpan = COLUMNS.length + 3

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

        <TableToolbar>
          <SearchInput
            value={searchDraft}
            onChange={setSearchDraft}
            onSearch={(q) => { setSearchDraft(q.trim()); setGlobalSearch(q.trim()) }}
            onClear={() => { setSearchDraft(''); setGlobalSearch('') }}
            placeholder="Search IP, name, vendor, model, credential…"
            className="flex-1 min-w-[240px] max-w-md"
          />

          <GroupSelect groups={groups} value={groupFilter} onChange={setGroupFilter} hideWhenEmpty />

          <SegmentedControl
            ariaLabel="Filter by status"
            value={statusFilter}
            onChange={setStatusFilter}
            items={[
              { key: 'all', label: 'All', count: statusCounts.all,
                title: 'Online and recently offline — the active estate' },
              { key: 'up', label: 'Online', count: statusCounts.up,
                title: 'Answered the most recent poll' },
              { key: 'down', label: 'Offline', count: statusCounts.down,
                title: 'Unreachable, but for less than 12 hours' },
              { key: 'inactive', label: 'Inactive IPs', count: statusCounts.inactive,
                title: 'No response for over 12 hours — likely no longer in use' },
            ]}
          />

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
                {COLUMNS.map((c) => (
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
          {view === 'grid' && filtered.length > 0 && (
            <label className="flex items-center gap-1.5 ui-meta" style={{ cursor: 'pointer' }}>
              <input
                type="checkbox"
                className="ui-check"
                checked={selectedIds.size === filtered.length}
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
            {selectedIds.size > 0 && (
              <>
                <span className="ui-meta ui-num">
                  {visibleSelected.length} selected
                  {hiddenSelectedCount > 0 && ` · ${hiddenSelectedCount} hidden by filters`}
                </span>
                <Button
                  size="sm"
                  icon={ScanLine}
                  loading={scanningIds.size > 0}
                  disabled={visibleSelected.length === 0}
                  onClick={() => forceScan(visibleSelected.map((d) => d.id))}
                  style={{ background: 'var(--accent-dim)', borderColor: 'var(--accent)', color: 'var(--accent-text)' }}
                >
                  Scan selected
                </Button>
                {canDelete && (
                  <Button
                    size="sm"
                    variant="danger"
                    icon={Trash2}
                    disabled={visibleSelected.length === 0 || deleting}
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
            They are excluded from All, Online and Offline, and return on
            their own the moment one of them responds again.
          </Callout>
        )}

        <TableContainer
          attached
          fill
          /* Passed as `footer`, not as a child: children live inside the
             scrolling region, so a footer there only surfaces after scrolling
             to the end of 1024 rows. */
          footer={
            <TableFooter
              left={loading ? 'Loading…' : `Showing ${filtered.length} of ${devices.length} device${devices.length !== 1 ? 's' : ''}`}
              right={`Sorted by ${COLUMNS.find((c) => c.key === sortKey)?.label ?? sortKey} · ${sortDir === 'asc' ? 'ascending' : 'descending'}`}
            />
          }
        >
          {loading ? (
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
            filtered.length === 0 ? emptyState : (
              <DeviceGrid
                devices={filtered}
                selectedIds={selectedIds}
                scanningIds={scanningIds}
                scanAllLoading={scanAllLoading}
                scanResults={scanResults}
                onToggleSelect={toggleSelect}
                onScan={(id) => forceScan([id])}
                onOpen={(id) => navigate(`/inventory/${id}`)}
                onDelete={setConfirmDelete}
              />
            )
          ) : (
            <table className="ui-table">
              <thead>
                <tr>
                  <th style={{ width: 40 }} scope="col">
                    <input
                      type="checkbox"
                      className="ui-check"
                      checked={filtered.length > 0 && selectedIds.size === filtered.length}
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
                {filtered.length === 0 ? (
                  <tr>
                    <td colSpan={colSpan} style={{ height: 'auto' }}>
                      {emptyState}
                    </td>
                  </tr>
                ) : filtered.map((d) => {
                  const isScanning = scanningIds.has(d.id)
                  const isSelected = selectedIds.has(d.id)
                  const scanResult = scanResults[d.id]
                  return (
                    <tr
                      key={d.id}
                      data-selected={isSelected || undefined}
                      onClick={() => navigate(`/inventory/${d.id}`)}
                      style={{ cursor: 'pointer' }}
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
                          to={`/inventory/${d.id}?tab=webui`}
                          title="Open web UI"
                          className="hover:underline"
                          style={{ color: 'var(--accent-text)' }}
                        >
                          {d.ip_address}
                        </Link>
                      </td>
                      <td title={d.display_name && d.hostname ? `Reported hostname: ${d.hostname}` : undefined}><Value>{d.display_name || d.hostname}</Value></td>
                      <td><Value>{d.vendor}</Value></td>
                      {/* Most agents implement no object that names a
                          hardware model, so this is routinely empty and the
                          cell says which it is rather than just "N/A". */}
                      <td title={d.model ? undefined : 'No ENTITY-MIB or vendor model object on this agent'}>
                        <Value fallback="Not reported">{d.model}</Value>
                      </td>
                      <td>
                        <Value fallback="Unclassified">{deviceTypeLabel(d.device_type)}</Value>
                      </td>
                      <td><UptimeCell row={uptimes[d.id]} status={d._status} /></td>
                      <td style={{ maxWidth: 200 }}>
                        {d._status === 'up'
                          ? (d.os_info
                            ? <span className="block truncate font-mono text-[11.5px]" title={d.os_info}>{d.os_info}</span>
                            : <span style={{ color: 'var(--text-muted)' }}>Pending poll</span>)
                          : <Value>{null}</Value>}
                      </td>
                      <td><StatusBadge status={d._status || 'unknown'} /></td>
                      <td>
                        <StatusBadge
                          status={d.snmp_status === 'on' ? 'on' : 'off'}
                          dot={false}
                        />
                      </td>
                      <td>
                        {d.credentials?.length
                          ? (
                            <span className="flex flex-wrap gap-1">
                              {d.credentials.slice(0, 2).map((c) => <Tag key={c.id ?? c.name}>{c.name}</Tag>)}
                              {d.credentials.length > 2 && (
                                <Tag>+{d.credentials.length - 2}</Tag>
                              )}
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
              </tbody>
            </table>
          )}
        </TableContainer>
      </div>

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

      <ConfirmDialog
        open={confirmBulkDelete}
        onClose={() => { if (!deleting) setConfirmBulkDelete(false) }}
        onConfirm={handleBulkDelete}
        loading={deleting}
        icon={Trash2}
        title={`Delete ${visibleSelected.length} device${visibleSelected.length !== 1 ? 's' : ''}?`}
        confirmLabel={`Delete ${visibleSelected.length} device${visibleSelected.length !== 1 ? 's' : ''}`}
        confirmText={visibleSelected.length >= BULK_TYPE_TO_CONFIRM ? 'DELETE' : undefined}
        message={`${namePreview(visibleSelected)} will be removed from inventory along with their monitoring history. This cannot be undone.`}
      />
    </>
  )
}

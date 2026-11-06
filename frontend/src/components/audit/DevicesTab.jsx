import { deviceName } from '../../utils/device'
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Server, Search, RefreshCw, ChevronLeft, ChevronRight, Filter, FileDown,
} from 'lucide-react'
import api from '../../api'
import {
  Button, Card, CardHeader, EmptyState, ErrorState, SelectField,
  TextField, TableContainer, TableFooter, SortHeader, TableSkeleton,
} from '../ui'
import { fmtDateTime, fmtRelative } from '../../utils/format'
import DeviceDossier from './DeviceDossier'
import ExportDialog from './ExportDialog'
import {
  BLANK, SEVERITY_STYLE, SNMP_STYLE, STATUS_STYLE, deviceTypeLabel,
} from './deviceMeta'

/**
 * The device estate, one row per device.
 *
 * This is the inventory read for review rather than for operation: the
 * Inventory panel exists to act on a device, this exists to account for it.
 * Clicking a row opens everything on file for that device.
 *
 * Three decisions worth keeping:
 *
 * Unrecorded values render as an em-dash and nothing else. No "unknown", no
 * guess. On this estate 93% of devices have no hostname and two have a
 * model, and a placeholder would turn that gap into an assertion the moment
 * the table is exported.
 *
 * Sorting puts blanks last in both directions, because a sort by a mostly
 * empty column otherwise opens with a page of empty cells.
 *
 * There is no score. "6 of 8 fields recorded" is a count of what is on
 * file; whether that is acceptable is a policy question, and policy
 * judgements belong to the Compliance tab where they are attached to a run
 * and a policy version that can be cited afterwards.
 */

const PAGE_SIZE = 50

const MISSING_FIELDS = [
  { value: '', label: 'Any' },
  { value: 'hostname', label: 'No hostname' },
  { value: 'vendor', label: 'No vendor' },
  { value: 'model', label: 'No model' },
  { value: 'os_info', label: 'No operating system' },
  { value: 'device_type', label: 'No device type' },
  { value: 'location', label: 'No location' },
]

const ALERT_CHOICES = [
  { value: '', label: 'Any' },
  { value: 'true', label: 'With open alerts' },
  { value: 'false', label: 'Without open alerts' },
]

function Cell({ value, mono = false, title }) {
  if (value === null || value === undefined || value === '') {
    return (
      <td style={{ color: 'var(--text-muted)' }} title="Not recorded">
        <span aria-label="Not recorded">{BLANK}</span>
      </td>
    )
  }
  return (
    <td className={`truncate ${mono ? 'ui-num' : ''}`} title={title || String(value)}>
      {value}
    </td>
  )
}

// `role` is used for one thing only: whether to offer the export. Reading
// the estate is open to every authenticated role, but an export
// concentrates the whole inventory into one portable file, which the
// reports API holds to admin or auditor. The button is hidden rather than
// shown and refused.
const EXPORT_ROLES = ['admin', 'auditor']

export default function DevicesTab({ role }) {
  const [page, setPage] = useState(null)
  const [facets, setFacets] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  const [query, setQuery] = useState('')
  const [applied, setApplied] = useState('')
  const [status, setStatus] = useState('')
  const [snmp, setSnmp] = useState('')
  const [deviceType, setDeviceType] = useState('')
  const [vendor, setVendor] = useState('')
  const [missing, setMissing] = useState('')
  const [alerts, setAlerts] = useState('')
  const [groupId, setGroupId] = useState('')
  const [groups, setGroups] = useState([])
  const [sortKey, setSortKey] = useState('ip_address')
  const [sortDir, setSortDir] = useState('asc')
  const [offset, setOffset] = useState(0)
  const [openId, setOpenId] = useState(null)
  const [exporting, setExporting] = useState(false)

  const params = useMemo(() => {
    const p = { limit: PAGE_SIZE, offset, sort: sortKey, order: sortDir }
    if (applied) p.q = applied
    if (status) p.status = status
    if (snmp) p.snmp_status = snmp
    if (deviceType) p.device_type = deviceType
    if (vendor) p.vendor = vendor
    if (missing) p.missing = missing
    if (alerts) p.with_alerts = alerts
    if (groupId) p.group_id = groupId
    return p
  }, [applied, status, snmp, deviceType, vendor, missing, alerts, groupId, sortKey, sortDir, offset])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.get('/audit/devices', { params })
      setPage(r.data)
      setError(null)
    } catch (err) {
      setPage(null)
      setError(err)
    } finally {
      setLoading(false)
    }
  }, [params])

  useEffect(() => { load() }, [load])

  useEffect(() => {
    // Facets are the distinct values actually present, so the filter lists
    // never offer a vendor the estate does not have. Loaded once: they move
    // when devices are added, not when a filter changes.
    api.get('/subnet-groups').then((r) => setGroups(r.data)).catch(() => setGroups([]))
    api.get('/audit/devices/facets')
      .then((r) => setFacets(r.data))
      .catch(() => setFacets(null))
  }, [])

  const sort = (key) => {
    if (key === sortKey) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'))
    } else {
      setSortKey(key)
      setSortDir('asc')
    }
    setOffset(0)
  }

  const filtered = Boolean(
    applied || status || snmp || deviceType || vendor || missing || alerts
  )

  const reset = () => {
    setQuery(''); setApplied(''); setStatus(''); setSnmp('')
    setDeviceType(''); setVendor(''); setMissing(''); setAlerts('')
    setOffset(0)
  }

  const applyQuery = () => { setApplied(query.trim()); setOffset(0) }

  /* What the export covers: the filters, not the page. Someone who has
     narrowed to 72 devices and clicks Export means those 72, not the fifty
     currently rendered. Sort is carried too so the document's order matches
     the screen it was taken from. */
  const exportFilters = useMemo(() => {
    const f = {}
    if (applied) f.q = applied
    if (status) f.status = status
    if (snmp) f.snmp_status = snmp
    if (deviceType) f.device_type = deviceType
    if (vendor) f.vendor = vendor
    if (missing) f.missing = missing
    if (alerts) f.with_alerts = alerts === 'true'
    if (groupId) f.group_id = Number(groupId)
    f.sort = sortKey
    f.order = sortDir
    return f
  }, [applied, status, snmp, deviceType, vendor, missing, alerts, groupId, sortKey, sortDir])

  const choose = (setter) => (e) => { setter(e.target.value); setOffset(0) }

  const total = page?.total ?? 0
  const shown = page?.devices?.length ?? 0
  const from = total === 0 ? 0 : offset + 1
  const to = offset + shown

  return (
    <div className="flex flex-col flex-1 min-h-0">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
        <div className="flex items-center gap-2 min-w-0">
          <Server size={15} style={{ color: 'var(--text-muted)' }} aria-hidden="true" />
          <span style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
            {page
              ? filtered
                ? <>
                    <strong style={{ color: 'var(--text-primary)' }}>{total.toLocaleString()}</strong>
                    {' of '}{page.total_unfiltered.toLocaleString()} devices match
                  </>
                : <>
                    <strong style={{ color: 'var(--text-primary)' }}>
                      {page.total_unfiltered.toLocaleString()}
                    </strong>
                    {' devices on record'}
                  </>
              : 'Loading the estate…'}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <Button size="sm" icon={RefreshCw} onClick={load} loading={loading}>
            Refresh
          </Button>
          {EXPORT_ROLES.includes(role) && (
            <Button
              size="sm" icon={FileDown} onClick={() => setExporting(true)}
              disabled={total === 0}
              title="Issues a document covering everything the current filters match, not just this page"
            >
              Export
            </Button>
          )}
        </div>
      </div>

      {/* Above the table, not below it: this is how to read the table, and
          under a thousand rows inside a scrolling card it would never be
          seen. */}
      <p className="ui-meta mt-0 mb-3">
        {!role
          ? 'An em-dash means no value has ever been recorded for that field. This view reports what is on file and does not score it.'
          : 'An em-dash means no value has ever been recorded for that field. This view reports what is on file and does not score it — judgements against policy are in the Compliance tab, where each one is attached to a run that can be cited.'}
      </p>

      <Card className="p-4 mb-4">
        <CardHeader
          title="Filters"
          action={filtered
            ? <Button size="sm" variant="ghost" onClick={reset}>Reset</Button>
            : null}
        />
        <div className="flex flex-wrap items-end gap-3 mt-3.5">
          <div className="flex-1 min-w-[240px] flex items-end gap-2">
            <TextField
              label="Search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && applyQuery()}
              placeholder="IP, hostname, vendor, model, OS or location"
              /* No `help` on any field in this row. `items-end` aligns the
                 bottom of the whole field, help text included, so a field
                 with help sat 20px above its neighbours -- measured at 269
                 against 289. The placeholder already says what this
                 matches. */
              className="flex-1"
            />
            <Button icon={Search} onClick={applyQuery} aria-label="Search the estate" />
          </div>

          {groups.length > 0 && (
            <SelectField label="Group" value={groupId}
              onChange={choose(setGroupId)} className="min-w-[160px]">
              <option value="">Any</option>
              {groups.map((g) => (
                <option key={g.id} value={g.id}>{g.name} ({g.device_count})</option>
              ))}
            </SelectField>
          )}

          <SelectField label="Reachability" value={status}
            onChange={choose(setStatus)} className="min-w-[140px]">
            <option value="">Any</option>
            {(facets?.statuses || []).map((s) => (
              <option key={s.value} value={s.value}>{s.label} ({s.count})</option>
            ))}
          </SelectField>

          <SelectField label="SNMP" value={snmp}
            onChange={choose(setSnmp)} className="min-w-[130px]">
            <option value="">Any</option>
            {(facets?.snmp_statuses || []).map((s) => (
              <option key={s.value} value={s.value}>{s.label} ({s.count})</option>
            ))}
          </SelectField>

          <SelectField label="Device type" value={deviceType}
            onChange={choose(setDeviceType)} className="min-w-[160px]">
            <option value="">Any</option>
            {(facets?.device_types || []).map((t) => (
              <option key={t.value} value={t.value}>
                {deviceTypeLabel(t.value) || t.label} ({t.count})
              </option>
            ))}
          </SelectField>

          <SelectField label="Vendor" value={vendor}
            onChange={choose(setVendor)} className="min-w-[160px]">
            <option value="">Any</option>
            {(facets?.vendors || []).map((v) => (
              <option key={v.value} value={v.value}>{v.label} ({v.count})</option>
            ))}
          </SelectField>

          <SelectField label="Not recorded" value={missing}
            onChange={choose(setMissing)} className="min-w-[180px]"
            title="Devices with no value on file for that field">
            {MISSING_FIELDS.map((f) => (
              <option key={f.value} value={f.value}>{f.label}</option>
            ))}
          </SelectField>

          <SelectField label="Alerts" value={alerts}
            onChange={choose(setAlerts)} className="min-w-[170px]">
            {ALERT_CHOICES.map((a) => (
              <option key={a.value} value={a.value}>{a.label}</option>
            ))}
          </SelectField>
        </div>
      </Card>

      {error ? (
        <ErrorState
          title="Unable to load the estate"
          description="The inventory query could not be completed."
          onRetry={load}
        />
      ) : loading && !page ? (
        <TableSkeleton rows={10} columns={8} />
      ) : total === 0 ? (
        <EmptyState
          icon={filtered ? Filter : Server}
          title={filtered ? 'No device matches these filters' : 'No devices on record'}
          description={filtered
            ? 'Widen or reset the filters to see the rest of the estate.'
            : 'Devices appear here once discovery or a manual entry has recorded them.'}
          action={filtered
            ? <Button size="sm" variant="ghost" onClick={reset}>Reset filters</Button>
            : null}
        />
      ) : (
        <>
          <TableContainer
            /* `fill` and the `footer` prop, not a sibling: the page itself
               does not scroll (the layout is flex with min-h-0), so without
               `fill` the card grew to its content height and the rows past
               the viewport, plus the pagination controls, became
               unreachable -- measured at a footer 2596px down a 857px
               page. Children live inside the scrolling region, so a footer
               passed as a child only surfaces after scrolling to the end. */
            fill
            footer={
              <TableFooter
                left={`${from.toLocaleString()}–${to.toLocaleString()} of ${total.toLocaleString()}`}
                right={
                  <span className="flex items-center gap-2">
                    <Button size="sm" variant="ghost" icon={ChevronLeft}
                      disabled={offset === 0 || loading}
                      onClick={() => setOffset((o) => Math.max(0, o - PAGE_SIZE))}>
                      Previous
                    </Button>
                    <Button size="sm" variant="ghost" icon={ChevronRight}
                      disabled={to >= total || loading}
                      onClick={() => setOffset((o) => o + PAGE_SIZE)}>
                      Next
                    </Button>
                  </span>
                }
              />
            }
          >
            <table className="ui-table">
              <thead>
                <tr>
                  <SortHeader label="IP address" columnKey="ip_address"
                    sortKey={sortKey} sortDir={sortDir} onSort={sort} width={140} />
                  {/* Width given like every other column. Left
                      unconstrained it was the only flexible one, so it
                      absorbed all the slack and opened a dead gap between
                      it and Vendor -- conspicuous here because 945 of 1017
                      hostnames are blank. */}
                  <SortHeader label="Name" columnKey="hostname"
                    sortKey={sortKey} sortDir={sortDir} onSort={sort} width={240} />
                  <SortHeader label="Vendor" columnKey="vendor"
                    sortKey={sortKey} sortDir={sortDir} onSort={sort} width={110} />
                  <SortHeader label="Model" columnKey="model"
                    sortKey={sortKey} sortDir={sortDir} onSort={sort} width={110} />
                  <SortHeader label="Type" columnKey="device_type"
                    sortKey={sortKey} sortDir={sortDir} onSort={sort} width={110} />
                  <SortHeader label="Reachability" columnKey="status"
                    sortKey={sortKey} sortDir={sortDir} onSort={sort} width={110} />
                  <th scope="col" style={{ width: 80 }}>SNMP</th>
                  <th scope="col" style={{ width: 110 }}>Alerts</th>
                  <th scope="col" style={{ width: 120 }}>Last polled</th>
                  <th scope="col" style={{ width: 90, textAlign: 'right' }}>Software</th>
                  <th scope="col" style={{ width: 70, textAlign: 'right' }}>Links</th>
                </tr>
              </thead>
              <tbody>
                {page.devices.map((d) => (
                  <tr
                    key={d.id}
                    className="row-hover cursor-pointer"
                    onClick={() => setOpenId(d.id)}
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault(); setOpenId(d.id)
                      }
                    }}
                    aria-label={`Open the record for ${deviceName(d)}`}
                  >
                    <td className="ui-num ui-cell-primary">{d.ip_address}</td>
                    <Cell value={d.display_name || d.hostname} />
                    <Cell value={d.vendor} />
                    <Cell value={d.model} />
                    <Cell value={deviceTypeLabel(d.device_type)} />
                    <td>
                      <span className="ui-badge"
                        style={STATUS_STYLE[d.status] || STATUS_STYLE.unknown}>
                        {d.status}
                      </span>
                    </td>
                    <td>
                      <span className="ui-badge"
                        style={SNMP_STYLE[d.snmp_status] || SNMP_STYLE.unknown}>
                        {d.snmp_status}
                      </span>
                    </td>
                    <td>
                      {d.open_alerts > 0 ? (
                        <span className="ui-badge"
                          style={SEVERITY_STYLE[d.worst_open_severity] || SEVERITY_STYLE.info}>
                          {d.open_alerts} {d.worst_open_severity}
                        </span>
                      ) : (
                        <span style={{ color: 'var(--text-muted)' }}>none</span>
                      )}
                    </td>
                    <td style={{ color: 'var(--text-muted)' }}>
                      {d.last_metric_at ? (
                        <span title={fmtDateTime(d.last_metric_at)}>
                          {fmtRelative(d.last_metric_at)}
                        </span>
                      ) : (
                        /* "never" rather than an em-dash: this is a measured
                           absence, not an unfilled field. */
                        <span title="No metric has ever been recorded">never</span>
                      )}
                    </td>
                    <td className="ui-num" style={{ textAlign: 'right' }}>
                      {d.software_count > 0
                        ? d.software_count.toLocaleString()
                        : <span style={{ color: 'var(--text-muted)' }}>0</span>}
                    </td>
                    <td className="ui-num" style={{ textAlign: 'right' }}>
                      {d.link_count > 0
                        ? d.link_count
                        : <span style={{ color: 'var(--text-muted)' }}>0</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableContainer>

        </>
      )}

      <DeviceDossier
        open={openId !== null}
        deviceId={openId}
        role={role}
        onClose={() => setOpenId(null)}
      />

      <ExportDialog
        open={exporting}
        onClose={() => setExporting(false)}
        scope="estate"
        filters={exportFilters}
        matching={total}
        total={page?.total_unfiltered ?? 0}
      />
    </div>
  )
}

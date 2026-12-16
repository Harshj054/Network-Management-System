import { deviceName } from '../utils/device'
import { useState, useEffect, useMemo, useCallback } from 'react'
import api from '../api'
import { ScrollText, Search, Download, RefreshCw, Save, Trash2, Bookmark } from 'lucide-react'
import {
  PageHeader, Button, Card, CardHeader, Value,
  TableContainer, TableFooter, EmptyState, ErrorState, TableSkeleton,
  SelectField, TextField, Modal, Switch, Callout, ConfirmDialog, friendlyError, useToast,
} from '../components/ui'
import { useAuth } from '../context/AuthContext'
import { fmtDateTime, downloadCsv } from '../utils/format'

// Syslog severities keep their conventional colour weighting: the four
// most serious levels read as danger, the rest recede.
const SEV_STYLE = {
  emergency: { background: 'var(--danger)', color: 'var(--on-danger)' },
  alert: { background: 'var(--danger)', color: 'var(--on-danger)' },
  critical: { background: 'var(--danger)', color: 'var(--on-danger)' },
  error: { background: 'var(--danger-dim)', color: 'var(--danger)' },
  warning: { background: 'var(--warning-dim)', color: 'var(--warning)' },
  notice: { background: 'var(--accent-dim)', color: 'var(--accent-text)' },
  info: { background: 'var(--bg-hover)', color: 'var(--text-secondary)' },
  debug: { background: 'var(--bg-hover)', color: 'var(--text-muted)' },
}

const SEV_OPTIONS = ['emergency', 'alert', 'critical', 'error', 'warning', 'notice', 'info', 'debug']

const RANGES = [
  { value: 1, label: 'Last 1 hour' },
  { value: 6, label: 'Last 6 hours' },
  { value: 24, label: 'Last 24 hours' },
  { value: 168, label: 'Last 7 days' },
]

/** Toggle chips whose options carry a value, a label and an optional count. */
function Chips({ label, options, value, onChange }) {
  return (
    <div>
      <span className="ui-label">{label}</span>
      <div className="flex flex-wrap gap-1">
        {options.map((o) => {
          const on = value.includes(o.value)
          return (
            <button key={o.value} type="button" aria-pressed={on} className="ui-badge"
                    onClick={() => onChange(on ? value.filter((x) => x !== o.value) : [...value, o.value])}
                    style={{ cursor: 'pointer', border: `1px solid ${on ? 'var(--accent)' : 'var(--border)'}`,
                             background: on ? 'var(--accent-dim)' : 'transparent',
                             color: on ? 'var(--accent-text)' : 'var(--text-secondary)' }}>
              {o.label}{o.count !== undefined && <span className="ui-num" style={{ opacity: 0.7 }}> {o.count}</span>}
            </button>
          )
        })}
        {!options.length && <span className="ui-meta">none in this period</span>}
      </div>
    </div>
  )
}

const EMPTY = { deviceId: '', severity: [], facility: [], appName: '', msgid: '', osType: [], keyword: '', hours: 24 }

function SaveFilterDialog({ current, existing, onClose, onSaved }) {
  const [name, setName] = useState(existing?.name || '')
  const [shared, setShared] = useState(existing?.shared || false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const toast = useToast()
  const save = async () => {
    if (!name.trim()) return setError('Give the filter a name.')
    setBusy(true); setError('')
    const body = { name: name.trim(), shared, filters: current }
    try {
      const r = existing ? await api.put(`/syslogs/filters/${existing.id}`, body) : await api.post('/syslogs/filters', body)
      toast.success('Filter saved'); onSaved(r.data); onClose()
    } catch (err) { setError(friendlyError(err)) } finally { setBusy(false) }
  }
  return (
    <Modal open onClose={onClose} icon={Bookmark} title={existing ? `Update “${existing.name}”` : 'Save filter'}
           description="Saves the current filters so they can be applied again in one click."
           footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
             <Button variant="primary" icon={Save} loading={busy} onClick={save}>Save</Button></>}>
      <div className="space-y-3">
        {error && <Callout tone="danger">{error}</Callout>}
        <TextField label="Name" required value={name} onChange={(e) => setName(e.target.value)} />
        <Switch checked={shared} onChange={setShared} label="Share with everyone who can read logs" />
      </div>
    </Modal>
  )
}

export default function Logs() {
  const { user } = useAuth()
  const [logs, setLogs] = useState([])
  const [devices, setDevices] = useState([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(false)
  const [f, setF] = useState(EMPTY)
  const [facets, setFacets] = useState(null)
  const [allFacilities, setAllFacilities] = useState(false)
  const [saved, setSaved] = useState([])
  const [savedId, setSavedId] = useState('')
  const [saving, setSaving] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const toast = useToast()
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }))
  const { deviceId, severity, facility, appName, msgid, osType, keyword, hours } = f

  useEffect(() => {
    api.get('/devices').then((r) => setDevices(r.data)).catch(() => {})
    api.get('/syslogs/filters').then((r) => setSaved(r.data)).catch(() => {})
  }, [])

  useEffect(() => {
    api.get('/syslogs/facets', { params: { hours: Math.min(hours, 720) } }).then((r) => setFacets(r.data)).catch(() => {})
  }, [hours])

  const loadLogs = useCallback(async () => {
    setLoading(true)
    const params = new URLSearchParams({
      limit: '500',
      start_time: new Date(Date.now() - hours * 3600000).toISOString(),
    })
    if (deviceId) params.append('device_id', deviceId)
    severity.forEach((s) => params.append('severity', s))
    facility.forEach((x) => params.append('facility', String(x)))
    osType.forEach((x) => params.append('os_type', x))
    if (appName.trim()) params.append('app_name', appName.trim())
    if (msgid.trim()) params.append('msgid', msgid.trim())
    if (keyword.trim()) params.append('keyword', keyword.trim())
    try {
      const r = await api.get('/syslogs', { params })
      setLogs(r.data)
      setLoadError(false)
    } catch {
      setLogs([])
      setLoadError(true)
    } finally {
      setLoading(false)
    }
  }, [deviceId, severity, facility, osType, appName, msgid, hours, keyword])

  // Pickers re-query immediately; the text fields are applied on demand
  // (Enter or Search) so typing does not hammer the API.
  useEffect(() => { loadLogs() }, [deviceId, severity, facility, osType, hours]) // eslint-disable-line react-hooks/exhaustive-deps

  const nameOfDevice = useCallback((id) => {
    const d = devices.find((x) => x.id === id)
    return d ? deviceName(d) : (id ? `Device #${id}` : null)
  }, [devices])

  const severityCounts = useMemo(() => {
    const counts = {}
    for (const l of logs) counts[l.severity] = (counts[l.severity] || 0) + 1
    return counts
  }, [logs])

  const hasFilters = JSON.stringify(f) !== JSON.stringify(EMPTY)

  const clearFilters = () => { setF(EMPTY); setSavedId('') }

  /* The shape the API stores for a saved filter. */
  const current = {
    device_id: deviceId ? Number(deviceId) : null, severity: severity.length ? severity : null,
    facility: facility.length ? facility : null, app_name: appName.trim() || null, msgid: msgid.trim() || null,
    os_type: osType.length ? osType : null, keyword: keyword.trim() || null, hours,
  }

  const applySaved = (id) => {
    setSavedId(id)
    const s = saved.find((x) => String(x.id) === String(id))
    if (!s) return
    const v = s.filters || {}
    setF({
      deviceId: v.device_id ? String(v.device_id) : '', severity: v.severity || [], facility: v.facility || [],
      appName: v.app_name || '', msgid: v.msgid || '', osType: v.os_type || [], keyword: v.keyword || '', hours: v.hours || 24,
    })
  }
  const selectedSaved = saved.find((x) => String(x.id) === String(savedId))
  const canChange = (s) => s && (s.mine || user?.role === 'admin')

  const removeSaved = async () => {
    try {
      await api.delete(`/syslogs/filters/${deleting.id}`)
      setSaved((xs) => xs.filter((x) => x.id !== deleting.id)); setSavedId(''); toast.success('Filter deleted')
    } catch (err) { toast.error('Unable to delete', friendlyError(err)) } finally { setDeleting(null) }
  }

  const facilityOptions = useMemo(() => {
    if (!facets) return []
    const present = new Map((facets.facilities || []).map((x) => [x.value, x.count]))
    const all = allFacilities ? facets.all_facilities : facets.all_facilities.filter((x) => present.has(x.value) || facility.includes(x.value))
    return all.map((x) => ({ value: x.value, label: x.label, count: present.get(x.value) }))
  }, [facets, allFacilities, facility])

  const osOptions = useMemo(() => {
    if (!facets) return []
    const present = new Map((facets.os_types || []).map((x) => [x.value, x.count]))
    return facets.all_os_types.map((x) => ({ value: x.value, label: x.label, count: present.get(x.value) }))
  }, [facets])

  const exportCsv = () => {
    if (logs.length === 0) return
    downloadCsv(
      `syslogs-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.csv`,
      [
        { label: 'Timestamp', value: (l) => fmtDateTime(l.timestamp) },
        { label: 'Device', value: (l) => l.hostname || nameOfDevice(l.device_id) || 'N/A' },
        { label: 'IP address', value: (l) => l.ip_address ?? '' },
        { label: 'OS type', value: (l) => l.os_type ?? '' },
        { label: 'Severity', value: (l) => l.severity ?? 'N/A' },
        { label: 'Facility', value: (l) => l.facility_name ?? l.facility ?? '' },
        { label: 'App', value: (l) => l.app_name ?? '' },
        { label: 'Message ID', value: (l) => l.msgid ?? '' },
        { label: 'Message', value: (l) => l.message ?? '' },
      ],
      logs
    )
    toast.success('Export started', `${logs.length} log entries written to CSV.`)
  }

  const osLabel = (v) => facets?.all_os_types?.find((x) => x.value === v)?.label || v

  return (
    <div className="anim-fade-up flex flex-col flex-1 min-h-0">
      <PageHeader
        title="System logs"
        subtitle="Syslog messages received from monitored network assets"
        actions={
          <>
            <Button icon={RefreshCw} onClick={loadLogs} loading={loading}>Refresh</Button>
            <Button icon={Download} onClick={exportCsv} disabled={logs.length === 0}>
              Export CSV
            </Button>
          </>
        }
      />

      <Card className="p-4 mb-4">
        <CardHeader
          title="Filters"
          action={
            <div className="flex items-center gap-2">
              <select className="ui-select" style={{ width: 200 }} value={savedId} aria-label="Saved filters"
                      onChange={(e) => applySaved(e.target.value)}>
                <option value="">Saved filters…</option>
                {saved.map((s) => <option key={s.id} value={s.id}>{s.name}{s.shared ? ' (shared)' : ''}{!s.mine && s.owner ? ` · ${s.owner}` : ''}</option>)}
              </select>
              {canChange(selectedSaved) && (
                <>
                  <Button size="sm" variant="ghost" icon={Save} onClick={() => setSaving({ existing: selectedSaved })}>Update</Button>
                  <Button size="sm" variant="ghost" icon={Trash2} onClick={() => setDeleting(selectedSaved)} aria-label="Delete saved filter" />
                </>
              )}
              <Button size="sm" variant="secondary" icon={Bookmark} onClick={() => setSaving({ existing: null })}>Save as…</Button>
              {hasFilters && <Button size="sm" variant="ghost" onClick={clearFilters}>Reset</Button>}
            </div>
          }
        />
        <div className="flex flex-wrap items-end gap-3 mt-3.5">
          <SelectField
            label="Device"
            value={deviceId}
            onChange={(e) => set('deviceId', e.target.value)}
            className="min-w-[170px]"
          >
            <option value="">All devices</option>
            {devices.map((d) => (
              <option key={d.id} value={d.id}>{deviceName(d)}</option>
            ))}
          </SelectField>

          <SelectField
            label="Time range"
            value={hours}
            onChange={(e) => set('hours', Number(e.target.value))}
            className="min-w-[150px]"
          >
            {RANGES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </SelectField>

          <TextField
            label="App name"
            value={appName}
            list="syslog-apps"
            onChange={(e) => set('appName', e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && loadLogs()}
            placeholder="e.g. sshd, LINK"
            className="min-w-[150px]"
          />
          <datalist id="syslog-apps">
            {(facets?.app_names || []).map((a) => <option key={a.value} value={a.value}>{a.count}</option>)}
          </datalist>

          <TextField
            label="Message ID"
            value={msgid}
            list="syslog-msgids"
            onChange={(e) => set('msgid', e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && loadLogs()}
            placeholder="e.g. LINK-3-UPDOWN"
            className="min-w-[170px]"
          />
          <datalist id="syslog-msgids">
            {(facets?.msgids || []).map((a) => <option key={a.value} value={a.value}>{a.count}</option>)}
          </datalist>

          <div className="flex-1 min-w-[240px] flex items-end gap-2">
            <TextField
              label="Keyword"
              value={keyword}
              onChange={(e) => set('keyword', e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && loadLogs()}
              placeholder="e.g. Interface Down"
              className="flex-1"
            />
            <Button icon={Search} onClick={loadLogs} aria-label="Search logs">Search</Button>
          </div>
        </div>
        <div className="grid gap-3 mt-3.5" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))' }}>
          <Chips label="Severity (none = all)" value={severity} onChange={(v) => set('severity', v)}
                 options={SEV_OPTIONS.map((s) => ({ value: s, label: s }))} />
          <div>
            <Chips label="Facility (none = all)" value={facility} onChange={(v) => set('facility', v)} options={facilityOptions} />
            <button type="button" className="ui-link text-[11.5px] mt-1" style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: 'var(--accent-text)' }}
                    onClick={() => setAllFacilities((x) => !x)}>
              {allFacilities ? 'Only facilities seen in this period' : 'Show all facilities'}
            </button>
          </div>
          <Chips label="Device OS type (none = all)" value={osType} onChange={(v) => set('osType', v)} options={osOptions} />
        </div>
      </Card>

      {saving && <SaveFilterDialog current={current} existing={saving.existing} onClose={() => setSaving(null)}
                                   onSaved={(row) => { setSaved((xs) => [...xs.filter((x) => x.id !== row.id), row].sort((a, b) => a.name.localeCompare(b.name))); setSavedId(String(row.id)) }} />}
      <ConfirmDialog open={Boolean(deleting)} onClose={() => setDeleting(null)} onConfirm={removeSaved}
                     title={`Delete “${deleting?.name}”?`} confirmLabel="Delete" message="The saved filter is removed." />

      {/* Severity breakdown of the current result set */}
      {!loading && logs.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 mb-3">
          <span className="ui-meta">Severity breakdown:</span>
          {SEV_OPTIONS.filter((s) => severityCounts[s]).map((s) => (
            <span key={s} className="ui-badge" style={SEV_STYLE[s]}>
              {s} <span className="ui-num">{severityCounts[s]}</span>
            </span>
          ))}
        </div>
      )}

      <TableContainer
        fill
        /* footer prop, not a child — children scroll, the footer must not. */
        footer={!loading && logs.length > 0 ? (
          <TableFooter
            left={`${logs.length} log entr${logs.length !== 1 ? 'ies' : 'y'}${logs.length === 500 ? ' (result limit reached)' : ''}`}
            right={RANGES.find((r) => r.value === hours)?.label}
          />
        ) : null}
      >
        {loading ? (
          <TableSkeleton rows={12} columns={7} dense />
        ) : loadError ? (
          <ErrorState
            title="Unable to load system logs"
            description="The syslog query could not be completed. Please retry."
            onRetry={loadLogs}
          />
        ) : logs.length === 0 ? (
          <EmptyState
            icon={ScrollText}
            title="No log entries found"
            description={hasFilters
              ? 'No syslog messages match the selected filters and time range.'
              : 'No syslog messages have been received in the selected time range.'}
            action={hasFilters ? <Button size="sm" onClick={clearFilters}>Clear filters</Button> : null}
          />
        ) : (
          <table className="ui-table ui-table-dense">
            <thead>
              <tr>
                <th style={{ width: 170 }} scope="col">Timestamp</th>
                <th style={{ width: 170 }} scope="col">Device</th>
                <th style={{ width: 95 }} scope="col">Severity</th>
                <th style={{ width: 85 }} scope="col">Facility</th>
                <th style={{ width: 110 }} scope="col">App</th>
                <th style={{ width: 140 }} scope="col">Message ID</th>
                <th scope="col">Message</th>
              </tr>
            </thead>
            <tbody>
              {logs.map((l, i) => (
                <tr key={`${l.timestamp}-${l.device_id}-${i}`}>
                  <td className="ui-num whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>
                    {fmtDateTime(l.timestamp)}
                  </td>
                  <td>
                    <Value>{l.hostname || nameOfDevice(l.device_id)}</Value>
                    <span className="ui-meta block">{[l.ip_address !== l.hostname ? l.ip_address : null, l.os_type && l.os_type !== 'unknown' ? osLabel(l.os_type) : null].filter(Boolean).join(' · ')}</span>
                  </td>
                  <td>
                    <span className="ui-badge" style={SEV_STYLE[l.severity] || SEV_STYLE.info}>
                      {l.severity || 'unknown'}
                    </span>
                  </td>
                  <td className="text-[12px]">{l.facility_name ?? l.facility ?? '—'}</td>
                  <td className="text-[12px] font-mono">{l.app_name ? <button type="button" className="ui-link" style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: 'var(--accent-text)' }} onClick={() => set('appName', l.app_name)}>{l.app_name}</button> : '—'}</td>
                  <td className="text-[12px] font-mono">{l.msgid ? <button type="button" className="ui-link" style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: 'var(--accent-text)' }} onClick={() => set('msgid', l.msgid)}>{l.msgid}</button> : '—'}</td>
                  <td className="ui-cell-primary font-mono text-[12px]" style={{ wordBreak: 'break-word' }}>
                    <Value>{l.message}</Value>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </TableContainer>
    </div>
  )
}

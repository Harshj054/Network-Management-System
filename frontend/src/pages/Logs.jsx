import { deviceName } from '../utils/device'
import { useState, useEffect, useMemo, useCallback } from 'react'
import api from '../api'
import { ScrollText, Search, Download, RefreshCw } from 'lucide-react'
import {
  PageHeader, Button, Card, CardHeader, Value,
  TableContainer, TableFooter, EmptyState, ErrorState, TableSkeleton,
  SelectField, TextField, useToast,
} from '../components/ui'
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

export default function Logs() {
  const [logs, setLogs] = useState([])
  const [devices, setDevices] = useState([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(false)
  const [deviceId, setDeviceId] = useState('')
  const [severity, setSeverity] = useState('')
  const [keyword, setKeyword] = useState('')
  const [hours, setHours] = useState(24)
  const toast = useToast()

  useEffect(() => {
    api.get('/devices').then((r) => setDevices(r.data)).catch(() => {})
  }, [])

  const loadLogs = useCallback(async () => {
    setLoading(true)
    const params = {
      limit: 500,
      start_time: new Date(Date.now() - hours * 3600000).toISOString(),
    }
    if (deviceId) params.device_id = deviceId
    if (severity) params.severity = severity
    if (keyword.trim()) params.keyword = keyword.trim()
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
  }, [deviceId, severity, hours, keyword])

  // Dropdown changes re-query immediately; the keyword field is applied on
  // demand so typing does not hammer the API.
  useEffect(() => { loadLogs() }, [deviceId, severity, hours]) // eslint-disable-line react-hooks/exhaustive-deps

  const nameOfDevice = useCallback((id) => {
    const d = devices.find((x) => x.id === id)
    return d ? deviceName(d) : (id ? `Device #${id}` : null)
  }, [devices])

  const severityCounts = useMemo(() => {
    const counts = {}
    for (const l of logs) counts[l.severity] = (counts[l.severity] || 0) + 1
    return counts
  }, [logs])

  const hasFilters = Boolean(deviceId || severity || keyword.trim()) || hours !== 24

  const clearFilters = () => {
    setDeviceId(''); setSeverity(''); setKeyword(''); setHours(24)
  }

  const exportCsv = () => {
    if (logs.length === 0) return
    downloadCsv(
      `syslogs-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.csv`,
      [
        { label: 'Timestamp', value: (l) => fmtDateTime(l.timestamp) },
        { label: 'Device', value: (l) => nameOfDevice(l.device_id) ?? 'N/A' },
        { label: 'Severity', value: (l) => l.severity ?? 'N/A' },
        { label: 'Message', value: (l) => l.message ?? '' },
      ],
      logs
    )
    toast.success('Export started', `${logs.length} log entries written to CSV.`)
  }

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
          action={hasFilters
            ? <Button size="sm" variant="ghost" onClick={clearFilters}>Reset</Button>
            : null}
        />
        <div className="flex flex-wrap items-end gap-3 mt-3.5">
          <SelectField
            label="Device"
            value={deviceId}
            onChange={(e) => setDeviceId(e.target.value)}
            className="min-w-[170px]"
          >
            <option value="">All devices</option>
            {devices.map((d) => (
              <option key={d.id} value={d.id}>{deviceName(d)}</option>
            ))}
          </SelectField>

          <SelectField
            label="Severity"
            value={severity}
            onChange={(e) => setSeverity(e.target.value)}
            className="min-w-[150px]"
          >
            <option value="">All severities</option>
            {SEV_OPTIONS.map((s) => (
              <option key={s} value={s}>{s.charAt(0).toUpperCase() + s.slice(1)}</option>
            ))}
          </SelectField>

          <SelectField
            label="Time range"
            value={hours}
            onChange={(e) => setHours(Number(e.target.value))}
            className="min-w-[150px]"
          >
            {RANGES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </SelectField>

          <div className="flex-1 min-w-[240px] flex items-end gap-2">
            <TextField
              label="Keyword"
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && loadLogs()}
              placeholder="e.g. Interface Down"
              className="flex-1"
            />
            <Button icon={Search} onClick={loadLogs} aria-label="Search logs">Search</Button>
          </div>
        </div>
      </Card>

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
          <TableSkeleton rows={12} columns={4} dense />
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
                <th style={{ width: 190 }} scope="col">Timestamp</th>
                <th style={{ width: 160 }} scope="col">Device</th>
                <th style={{ width: 110 }} scope="col">Severity</th>
                <th scope="col">Message</th>
              </tr>
            </thead>
            <tbody>
              {logs.map((l, i) => (
                <tr key={l.id ?? i}>
                  <td className="ui-num whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>
                    {fmtDateTime(l.timestamp)}
                  </td>
                  <td><Value>{nameOfDevice(l.device_id)}</Value></td>
                  <td>
                    <span className="ui-badge" style={SEV_STYLE[l.severity] || SEV_STYLE.info}>
                      {l.severity || 'unknown'}
                    </span>
                  </td>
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

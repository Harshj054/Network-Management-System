import { useState, useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import api from '../api'
import GroupSelectWithCreate from '../components/subnets/GroupSelectWithCreate'
import CsvColumnMapper from '../components/discovery/CsvColumnMapper'
import { parseCsvRows, hasHeader, buildMappedRows, mappingFromSuggestion } from '../components/discovery/csv'
import {
  Radar, CheckCircle2, XCircle, HelpCircle, Server, Loader2, ArrowRight, CircleStop, FileUp, Info,
} from 'lucide-react'
import {
  PageHeader, Button, Card, CardHeader, StatusBadge, TableContainer, TableFooter,
  Value, EmptyState, Callout, TableSkeleton, TextField, SelectField, SegmentedControl,
  ConfirmDialog, useToast, friendlyError, Checkbox, Tag,
} from '../components/ui'

const RESULT_ICON = {
  up: CheckCircle2,
  down: HelpCircle,
  error: XCircle,
}

const RESULT_STATUS = {
  up: 'up',
  down: 'unknown',
  error: 'error',
}

// Matches MAX_SCAN_ADDRESSES on the server: a whole /16.
const MAX_ADDRESSES = 65536
// Scans at least this big ask before they start.
const CONFIRM_ABOVE = 4096
// Rows drawn at once. A /16 has 65,536 results and drawing them all stalls the page.
const ROW_LIMIT = 2000
// Results this many or fewer open on "All"; bigger scans open on "Responding".
const SHOW_ALL_UP_TO = 1024
// Until the server says otherwise; DISCOVERY_CONCURRENCY in .env.
const DEFAULT_CONCURRENCY = 128
// Same cap as the group-import CSV endpoint. 65,536 IPs need about 1 MB.
const CSV_MAX_BYTES = 2_000_000
const CSV_EXAMPLE = '192.168.1.10\n192.168.1.11\n10.0.0.5'
const CSV_HEADER_EXAMPLE = 'ip,location,asset_tag,owner\n192.168.1.10,DC1 rack 4,A-1001,Network team'

const METHODS = [
  { key: 'ip', label: 'Single IP' },
  { key: 'subnet', label: 'Subnet' },
  { key: 'range', label: 'IP range' },
  { key: 'csv', label: 'CSV file' },
]

const fmt = (n) => Number(n).toLocaleString()

/** An IPv4 address as a number, or null. */
function ipv4ToInt(text) {
  const t = text.trim()
  if (!/^\d{1,3}(\.\d{1,3}){3}$/.test(t)) return null
  const parts = t.split('.').map(Number)
  if (parts.some((p) => p > 255)) return null
  return ((parts[0] * 256 + parts[1]) * 256 + parts[2]) * 256 + parts[3]
}

const looksIpv6 = (text) => text.includes(':')

/** How many hosts a subnet holds, as the scanner counts them, or null. */
function subnetHosts(text) {
  const m = text.trim().match(/^([^/]+)\/(\d{1,2})$/)
  if (!m || ipv4ToInt(m[1]) === null) return null
  const prefix = Number(m[2])
  if (prefix > 32) return null
  const size = 2 ** (32 - prefix)
  return size > 2 ? size - 2 : size
}

function tooMany(count) {
  return `That is ${fmt(count)} addresses. One scan can cover at most ${fmt(MAX_ADDRESSES)} (a /16).`
}

/** One IP per line, no header. Blank lines are ignored; duplicates are kept once. */
function readCsvIps(text) {
  const ips = []
  const errors = []
  const seen = new Set()
  let duplicates = 0
  String(text).split(/\r?\n/).forEach((raw, index) => {
    const value = raw.trim()
    if (!value) return
    if (ipv4ToInt(value) === null && !looksIpv6(value)) {
      errors.push(`Line ${index + 1}: “${value}” is not an IP address`)
      return
    }
    if (seen.has(value)) { duplicates += 1; return }
    seen.add(value)
    ips.push(value)
  })
  if (ips.length > MAX_ADDRESSES) errors.push(tooMany(ips.length))
  return { ips, duplicates, errors }
}

/**
 * What the form would scan: the target string sent to the server, how many
 * addresses it covers, and what is wrong with it. IPv6 is passed through for
 * the server to check, with no count.
 */
function describeTarget(method, {
  ip, subnet, rangeStart, rangeEnd, csvIps, csvErrors, csvFileName,
}) {
  if (method === 'ip') {
    const v = ip.trim()
    if (!v) return { target: '', count: 0, error: '' }
    if (looksIpv6(v)) return { target: v, count: null, error: '' }
    if (ipv4ToInt(v) === null) return { target: v, count: 0, error: 'Enter a valid IP address, such as 192.168.1.10.' }
    return { target: v, count: 1, error: '' }
  }

  if (method === 'subnet') {
    const v = subnet.trim()
    if (!v) return { target: '', count: 0, error: '' }
    const parts = v.split(/[\s,;]+/).filter(Boolean)
    if (parts.some(looksIpv6)) return { target: v, count: null, error: '' }
    let count = 0
    for (const part of parts) {
      const hosts = subnetHosts(part)
      if (hosts === null) {
        return { target: v, count: 0, error: `“${part}” is not a subnet. Use CIDR form, such as 192.168.1.0/24.` }
      }
      count += hosts
    }
    if (count > MAX_ADDRESSES) return { target: v, count, error: tooMany(count) }
    return { target: v, count, error: '' }
  }

  if (method === 'csv') {
    const label = csvFileName ? `${csvFileName} · ${fmt(csvIps.length)} addresses` : ''
    if (!csvFileName) return { target: '', count: 0, error: '' }
    if (csvErrors.length) return { target: label, count: csvIps.length, error: csvErrors[0] }
    if (!csvIps.length) return { target: label, count: 0, error: 'Add at least one IP address to the CSV.' }
    return { target: label, count: csvIps.length, error: '' }
  }

  const start = rangeStart.trim()
  const end = rangeEnd.trim()
  if (!start || !end) return { target: '', count: 0, error: '', startError: '', endError: '' }
  const target = `${start}-${end}`
  if (looksIpv6(start) || looksIpv6(end)) return { target, count: null, error: '' }
  const a = ipv4ToInt(start)
  const b = ipv4ToInt(end)
  if (a === null || b === null) {
    return {
      target, count: 0, error: 'invalid',
      startError: a === null ? 'Enter a valid IP address.' : '',
      endError: b === null ? 'Enter a valid IP address.' : '',
    }
  }
  if (b < a) return { target, count: 0, error: 'order', endError: 'The end IP must not come before the start IP.' }
  const count = b - a + 1
  if (count > MAX_ADDRESSES) return { target, count, error: 'size', endError: tooMany(count) }
  return { target, count, error: '' }
}

/** "about 4 min", from addresses and hosts probed at once (a dead host costs about a second). */
function estimate(count, concurrency) {
  const seconds = Math.ceil(count / Math.max(1, concurrency)) * 1.05 + 3
  return `about ${duration(seconds)}`
}

function duration(seconds) {
  const s = Math.max(1, Math.round(seconds))
  if (s < 60) return `${s} s`
  const m = Math.round(s / 60)
  if (m < 60) return `${m} min`
  return `${Math.floor(m / 60)} h ${m % 60} min`
}

/** Split "a - b", "a–b" or "a to b" pasted into one box. */
function splitPastedRange(text) {
  const m = text.trim().match(/^(\S+?)\s*(?:-|–|—|\s+to\s+)\s*(\S+)$/i)
  if (!m) return null
  const [, a, b] = m
  const okA = ipv4ToInt(a) !== null || looksIpv6(a)
  const okB = ipv4ToInt(b) !== null || looksIpv6(b)
  return okA && okB ? [a, b] : null
}

export default function Discovery() {
  const [method, setMethod] = useState('subnet')
  const [ip, setIp] = useState('')
  const [subnet, setSubnet] = useState('192.168.1.0/24')
  const [rangeStart, setRangeStart] = useState('')
  const [rangeEnd, setRangeEnd] = useState('')
  const [csvIps, setCsvIps] = useState([])
  const [csvDuplicates, setCsvDuplicates] = useState(0)
  const [csvErrors, setCsvErrors] = useState([])
  const [csvFileName, setCsvFileName] = useState('')
  const [showCsvHelp, setShowCsvHelp] = useState(false)
  // Task 6.1: a CSV with a header row maps its columns onto fields.
  const [csvTable, setCsvTable] = useState(null) // { headers, rows }
  const [csvTargets, setCsvTargets] = useState([])
  const [csvMapping, setCsvMapping] = useState({})
  const [csvRows, setCsvRows] = useState([])
  const [detectServices, setDetectServices] = useState(false)
  const [credentialId, setCredentialId] = useState('')
  const [groupId, setGroupId] = useState('')
  const [groupName, setGroupName] = useState('')
  const [credentials, setCredentials] = useState([])
  const [results, setResults] = useState([])
  const [scanning, setScanning] = useState(false)
  const [status, setStatus] = useState(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [scannedTarget, setScannedTarget] = useState('')
  const [concurrency, setConcurrency] = useState(DEFAULT_CONCURRENCY)
  const [confirmOpen, setConfirmOpen] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [stopped, setStopped] = useState(false)
  const [resultFilter, setResultFilter] = useState('all')
  const pollRef = useRef(null)
  const navigate = useNavigate()
  const toast = useToast()
  const { user } = useAuth()

  const plan = describeTarget(method, {
    ip, subnet, rangeStart, rangeEnd, csvIps, csvErrors, csvFileName,
  })
  const canStart = Boolean(plan.target) && !plan.error

  const showResults = (data, wasStopped) => {
    setResults(data)
    setStopped(Boolean(wasStopped))
    setResultFilter(data.length > SHOW_ALL_UP_TO ? 'responding' : 'all')
  }

  /** Put a target from the server back into the form, on reload mid-scan. */
  const restoreTarget = (m, target) => {
    if (m === 'csv') {
      // The file itself is not persisted; keep the method and its label.
      setMethod('csv')
      setCsvFileName('Previous CSV upload')
      setCsvIps([]); setCsvDuplicates(0); setCsvErrors([])
      return
    }
    if (!target) return
    if (m === 'ip') { setMethod('ip'); setIp(target) }
    else if (m === 'range') {
      const parts = splitPastedRange(target)
      setMethod('range')
      if (parts) { setRangeStart(parts[0]); setRangeEnd(parts[1]) }
    } else { setMethod('subnet'); setSubnet(target) }
  }

  useEffect(() => {
    api.get('/credentials')
      .then((r) => setCredentials(r.data))
      .catch(() => {})
      .finally(() => setLoading(false))

    api.get('/discovery/scan/status').then((r) => {
      if (r.data.concurrency) setConcurrency(r.data.concurrency)
      if (r.data.group_id) setGroupId(`g:${r.data.group_id}`)
      if (r.data.running) {
        setScanning(true)
        setStatus(r.data)
        setStopping(Boolean(r.data.stopping))
        const label = r.data.target_label || r.data.subnet || ''
        restoreTarget(r.data.method, r.data.subnet || label)
        setScannedTarget(label)
        startPolling()
      } else if (r.data.results_count > 0) {
        setStatus(r.data)
        const label = r.data.target_label || r.data.subnet || ''
        setScannedTarget(label)
        restoreTarget(r.data.method, r.data.subnet || label)
        api.get('/discovery/scan/results')
          .then((res) => showResults(res.data, r.data.stopped))
          .catch(() => {})
      }
    }).catch(() => {})

    return () => clearInterval(pollRef.current)
  }, [])

  const startPolling = () => {
    clearInterval(pollRef.current)
    pollRef.current = setInterval(async () => {
      try {
        const s = await api.get('/discovery/scan/status')
        setStatus(s.data)
        if (!s.data.running) {
          clearInterval(pollRef.current)
          setScanning(false)
          setStopping(false)
          const r = await api.get('/discovery/scan/results')
          showResults(r.data, s.data.stopped)
          const up = r.data.filter((x) => x.status === 'up').length
          if (s.data.stopped) {
            toast.success('Discovery stopped', `${fmt(up)} of ${fmt(r.data.length)} checked addresses responded.`)
          } else {
            toast.success('Discovery complete', `${fmt(up)} of ${fmt(r.data.length)} addresses responded.`)
          }
        }
      } catch { /* keep polling; a transient failure is not fatal */ }
    }, 2000)
  }

  const requestScan = () => {
    if (!canStart) return
    if (plan.count !== null && plan.count > CONFIRM_ABOVE) setConfirmOpen(true)
    else runScan()
  }

  const runScan = async () => {
    setConfirmOpen(false)
    setError('')
    setResults([])
    setStopped(false)
    setStatus({ progress: 0, total: plan.count || 0, up_count: 0, phase: 'scanning' })
    setScanning(true)
    setScannedTarget(plan.target)
    try {
      const body = {
        method,
        credential_id: credentialId ? Number(credentialId) : null,
        group_id: groupId ? Number(groupId.slice(2)) : null,
      }
      if (method === 'csv') {
        body.targets = csvIps
        const withValues = csvRows.filter((r) => Object.keys(r.values).length)
        if (csvTable && withValues.length) body.csv_rows = withValues
      } else body.subnet = plan.target
      body.detect_services = detectServices
      await api.post('/discovery/scan', body)
      startPolling()
    } catch (err) {
      setError(friendlyError(err, 'The discovery scan could not be started.'))
      setScanning(false)
      setStatus(null)
    }
  }

  const stopScan = async () => {
    setStopping(true)
    try {
      await api.post('/discovery/scan/stop')
    } catch (err) {
      setStopping(false)
      toast.error('Could not stop the scan', friendlyError(err, 'Try again.'))
    }
  }

  const onRangeStartChange = (value) => {
    const parts = splitPastedRange(value)
    if (parts) { setRangeStart(parts[0]); setRangeEnd(parts[1]) }
    else setRangeStart(value)
  }

  const applyMapping = (table, mapping) => {
    const built = buildMappedRows(table.rows, mapping)
    setCsvIps(built.ips)
    setCsvRows(built.rows)
    setCsvDuplicates(built.duplicates)
    const errors = [...built.errors]
    if (built.ips.length > MAX_ADDRESSES) errors.push(tooMany(built.ips.length))
    setCsvErrors(errors)
  }

  const onMappingChange = (next) => {
    setCsvMapping(next)
    if (csvTable) applyMapping(csvTable, next)
  }

  const onCsvFile = async (e) => {
    const file = e.target.files?.[0]
    setCsvTable(null); setCsvRows([]); setCsvMapping({})
    if (!file) {
      setCsvFileName(''); setCsvIps([]); setCsvErrors([]); setCsvDuplicates(0)
      return
    }
    setCsvFileName(file.name)
    if (file.size > CSV_MAX_BYTES) {
      setCsvIps([]); setCsvDuplicates(0)
      setCsvErrors(['The file is too large. Upload at most 2 MB.'])
      return
    }
    try {
      const text = await file.text()
      const table = parseCsvRows(text)
      if (hasHeader(table)) {
        const headers = table[0]
        const next = { headers, rows: table.slice(1) }
        let mapping = {}
        try {
          const r = await api.post('/inventory/fields/csv/preview', { headers })
          setCsvTargets(r.data.targets || [])
          mapping = mappingFromSuggestion(headers, r.data.mapping)
        } catch {
          setCsvTargets([{ value: 'ip', label: 'IP address', kind: 'ip' }])
        }
        setCsvTable(next)
        setCsvMapping(mapping)
        applyMapping(next, mapping)
        return
      }
      const parsed = readCsvIps(text)
      setCsvIps(parsed.ips)
      setCsvDuplicates(parsed.duplicates)
      setCsvErrors(parsed.errors)
    } catch {
      setCsvIps([]); setCsvDuplicates(0)
      setCsvErrors(['The file could not be read. Try saving it as plain text CSV.'])
    }
  }

  const upCount = results.filter((r) => r.status === 'up').length
  const otherCount = results.length - upCount
  const snmpCreds = credentials.filter((c) => c.type === 'snmp_v2c' || c.type === 'snmp_v3')

  const sorted = [...results].sort((a, b) => (a.status === 'up' ? 0 : 1) - (b.status === 'up' ? 0 : 1))
  const filtered = resultFilter === 'responding' ? sorted.filter((r) => r.status === 'up') : sorted
  const shown = filtered.slice(0, ROW_LIMIT)
  const hasServices = results.some((r) => r.services?.length || r.roles?.length)

  const countText = plan.count === null
    ? 'IPv6 target. The server checks the size when the scan starts.'
    : plan.count > 0 && !plan.error
      ? `${fmt(plan.count)} address${plan.count !== 1 ? 'es' : ''} · ${estimate(plan.count, concurrency)}`
      : null

  // Progress while scanning.
  const total = status?.total || 0
  const done = status?.progress || 0
  const pct = total ? Math.min(100, (done / total) * 100) : 0
  const elapsed = status?.elapsed_seconds
  const saving = status?.phase === 'saving' || status?.phase === 'probing'
  const probing = status?.phase === 'probing'
  const remaining = elapsed && done > 0 && done < total ? ((total - done) * elapsed) / done : null

  const disabled = scanning
  const scanLabel = scanning ? 'Scanning…' : 'Run active scan'

  return (
    <div className="anim-fade-up flex flex-col flex-1 min-h-0">
      <PageHeader
        title="Discovery"
        subtitle="Sweep an address, subnet or range for live hosts and fingerprint them over SNMP"
        actions={
          results.length > 0 && !scanning
            ? <Button
                icon={Server}
                iconRight={ArrowRight}
                onClick={() => {
                  try {
                    if (groupId) localStorage.setItem('nms_inventory_group', groupId)
                  } catch { /* the link still works without the remembered scope */ }
                  navigate('/inventory')
                }}
              >
                View in inventory
              </Button>
            : null
        }
      />

      {/* Scan configuration */}
      <Card className="p-5 mb-4">
        <CardHeader title="Scan configuration" />
        <form
          onSubmit={(e) => { e.preventDefault(); requestScan() }}
          className="mt-4"
        >
          <div className="mb-4">
            <p className="ui-label" id="scan-method-label">Scan by</p>
            <SegmentedControl
              ariaLabel="Scan by"
              value={method}
              onChange={(m) => { if (!disabled) setMethod(m) }}
              items={METHODS.map((m) => ({ ...m, title: disabled ? 'A scan is running' : undefined }))}
            />
          </div>

          <div className="flex flex-wrap items-start gap-4">
            {method === 'ip' && (
              <TextField
                key="ip"
                label="IP address"
                required
                value={ip}
                onChange={(e) => setIp(e.target.value)}
                placeholder="192.168.1.10"
                disabled={disabled}
                error={plan.error || undefined}
                help={countText || 'One address to ping and fingerprint.'}
                className="flex-1 min-w-[220px]"
                autoComplete="off"
                spellCheck={false}
              />
            )}

            {method === 'subnet' && (
              <TextField
                key="subnet"
                label="Target subnet"
                required
                value={subnet}
                onChange={(e) => setSubnet(e.target.value)}
                placeholder="192.168.1.0/24"
                disabled={disabled}
                error={plan.error || undefined}
                help={countText || 'CIDR range to sweep. Every address in range is tracked afterwards.'}
                className="flex-1 min-w-[220px]"
                autoComplete="off"
                spellCheck={false}
              />
            )}

            {method === 'range' && (
              <>
                <TextField
                  key="range-start"
                  label="Start IP"
                  required
                  value={rangeStart}
                  onChange={(e) => onRangeStartChange(e.target.value)}
                  placeholder="192.168.50.0"
                  disabled={disabled}
                  error={plan.startError || undefined}
                  help={countText || 'First address to scan. Pasting “start-end” fills both boxes.'}
                  className="flex-1 min-w-[180px]"
                  autoComplete="off"
                  spellCheck={false}
                />
                <TextField
                  key="range-end"
                  label="End IP"
                  required
                  value={rangeEnd}
                  onChange={(e) => setRangeEnd(e.target.value)}
                  placeholder="192.168.100.255"
                  disabled={disabled}
                  error={plan.endError || undefined}
                  help={plan.endError ? undefined : 'Last address, included in the scan.'}
                  className="flex-1 min-w-[180px]"
                  autoComplete="off"
                  spellCheck={false}
                />
              </>
            )}

            {method === 'csv' && (
              <div className="flex-1 min-w-[320px]">
                <div className="flex items-center gap-2">
                  <p className="ui-label m-0">CSV file</p>
                  <button
                    type="button"
                    className="ui-icon-btn ui-icon-btn-sm"
                    aria-label={showCsvHelp ? 'Hide CSV format help' : 'Show CSV format help'}
                    aria-expanded={showCsvHelp}
                    title="CSV format help"
                    onClick={() => setShowCsvHelp((v) => !v)}
                  >
                    <Info size={13} aria-hidden="true" />
                  </button>
                </div>
                <input
                  type="file"
                  accept=".csv,text/csv,text/plain"
                  aria-label="CSV file with one IP address per line"
                  className="ui-input"
                  disabled={disabled}
                  onChange={onCsvFile}
                />
                {showCsvHelp && (
                  <div
                    className="mt-2"
                    style={{
                      padding: 10,
                      background: 'var(--bg-elevated)',
                      border: '1px solid var(--border)',
                      borderRadius: 'var(--r-sm)',
                    }}
                  >
                    <p className="ui-eyebrow mb-1">Example CSV</p>
                    <pre className="font-mono text-[12px] m-0" style={{ color: 'var(--text-secondary)' }}>
                      {CSV_EXAMPLE}
                    </pre>
                    <p className="ui-help m-0 mt-1">
                      One IP per line, no header. Blank lines are ignored.
                    </p>
                    <p className="ui-eyebrow mb-1 mt-3">Or with a header row</p>
                    <pre className="font-mono text-[12px] m-0" style={{ color: 'var(--text-secondary)' }}>
                      {CSV_HEADER_EXAMPLE}
                    </pre>
                    <p className="ui-help m-0 mt-1">
                      Map each column to the IP address, a standard field (location, name, type,
                      latitude, longitude, site) or a custom field. Values are saved once the scan
                      has added the devices.
                    </p>
                  </div>
                )}
                {csvFileName && (
                  <p className="ui-help mt-2">
                    <FileUp size={12} aria-hidden="true" /> <strong>{csvFileName}</strong> ·{' '}
                    {fmt(csvIps.length)} address{csvIps.length !== 1 ? 'es' : ''}
                    {csvDuplicates > 0 && ` · ${fmt(csvDuplicates)} duplicate${csvDuplicates !== 1 ? 's' : ''} skipped`}
                  </p>
                )}
                {csvTable && (
                  <div className="mt-3">
                    <p className="ui-label">Columns</p>
                    <CsvColumnMapper
                      headers={csvTable.headers}
                      sample={csvTable.rows[0] || []}
                      targets={csvTargets}
                      mapping={csvMapping}
                      onChange={onMappingChange}
                      disabled={disabled}
                    />
                  </div>
                )}
                {csvErrors.length > 0 && (
                  <div className="mt-2">
                    <Callout tone="danger" icon={XCircle}>
                      {csvErrors.slice(0, 5).join(' · ')}
                      {csvErrors.length > 5 && ` · +${csvErrors.length - 5} more`}
                    </Callout>
                  </div>
                )}
              </div>
            )}

            <GroupSelectWithCreate
              value={groupId}
              onChange={(next, group) => {
                if (disabled) return
                setGroupId(next)
                setGroupName(group?.name || '')
              }}
              disabled={disabled}
              allowCreate={user?.role === 'admin' || user?.role === 'operator'}
              className="min-w-[220px]"
            />

            <SelectField
              label="Credential profile"
              value={credentialId}
              onChange={(e) => setCredentialId(e.target.value)}
              disabled={disabled}
              help={snmpCreds.length === 0
                ? 'No SNMP profiles configured yet.'
                : 'Used for SNMP fingerprinting of responding hosts.'}
              className="min-w-[220px]"
            >
              <option value="">All SNMP credentials</option>
              {snmpCreds.map((c) => (
                <option key={c.id} value={c.id}>{c.name} ({c.type})</option>
              ))}
            </SelectField>
            <div style={{ paddingTop: 26 }}>
              <Checkbox
                label="Detect services and protocols"
                description="SSH, Telnet, HTTP(S), SMTP, POP3, WMI/WinRM, JMX, SOAP/REST, LDAP/Kerberos, SNMPv3"
                checked={detectServices}
                disabled={disabled}
                onChange={(e) => setDetectServices(e.target.checked)}
              />
            </div>
            <div style={{ paddingTop: 22 }}>
              <Button
                type="submit"
                variant="primary"
                icon={Radar}
                loading={scanning}
                disabled={!canStart || scanning}
              >
                {scanLabel}
              </Button>
            </div>
          </div>
        </form>
        {error && <div className="mt-4"><Callout tone="danger" icon={XCircle}>{error}</Callout></div>}
      </Card>

      {/* In-progress state */}
      {scanning && (
        <Card className="p-4 mb-4" style={{ borderColor: 'var(--accent)' }}>
          <div className="flex items-center gap-3">
            <Loader2 size={18} className="animate-spin shrink-0" style={{ color: 'var(--accent-text)' }} aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <p className="text-[13px] font-medium" style={{ color: 'var(--text-primary)' }}>
                {probing ? 'Detecting services on ' : saving ? 'Saving results for ' : stopping ? 'Stopping scan of ' : 'Scanning '}
                <span className="font-mono">{scannedTarget}</span>
              </p>
              <p className="ui-meta" aria-live="polite">
                {probing
                  ? `Probing ${fmt(status?.probing || 0)} responding hosts for protocols and services.`
                  : saving
                  ? `Adding ${fmt(done)} checked addresses to inventory.`
                  : stopping
                    ? `Finishing the hosts already being checked. ${fmt(done)} of ${fmt(total)} checked so far.`
                    : <>
                        Checked <span className="ui-num">{fmt(done)}</span> of <span className="ui-num">{fmt(total)}</span>
                        {' · '}<span className="ui-num" style={{ color: 'var(--success)' }}>{fmt(status?.up_count || 0)}</span> responding
                        {elapsed != null && <> · {duration(elapsed)} elapsed</>}
                        {remaining != null && <> · about {duration(remaining)} left</>}
                      </>}
              </p>
            </div>
            {!saving && (
              <Button
                variant="ghost"
                icon={CircleStop}
                onClick={stopScan}
                loading={stopping}
                disabled={stopping}
              >
                {stopping ? 'Stopping…' : 'Stop scan'}
              </Button>
            )}
          </div>
          <div
            className="mt-3 rounded-full overflow-hidden"
            style={{ height: 4, background: 'var(--bg-hover)' }}
            role="progressbar"
            aria-label="Discovery scan progress"
            aria-valuemin={0}
            aria-valuemax={total || undefined}
            aria-valuenow={saving ? undefined : done}
          >
            <div
              className={`h-full ${saving || !total ? 'anim-pulse' : ''}`}
              style={{
                width: saving || !total ? '100%' : `${pct}%`,
                background: 'var(--accent)',
                opacity: saving || !total ? 0.6 : 1,
                transition: 'width 0.6s ease',
              }}
            />
          </div>
        </Card>
      )}

      {/* Summary */}
      {results.length > 0 && !scanning && (
        <>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 mb-4">
            {[
              { label: 'Hosts responding', value: upCount, color: 'var(--success)', sub: 'Saved to inventory' },
              { label: 'No response', value: otherCount, color: 'var(--warning)', sub: 'Tracked as unknown' },
              { label: stopped ? 'Addresses checked' : 'Addresses scanned', value: results.length, color: 'var(--accent-text)', sub: scannedTarget },
            ].map((s) => (
              <Card key={s.label} className="p-4">
                <p className="ui-eyebrow">{s.label}</p>
                <p className="ui-num font-semibold leading-none mt-2" style={{ fontSize: 24, color: s.color }}>
                  {fmt(s.value)}
                </p>
                <p className="ui-meta mt-2 truncate font-mono">{s.sub}</p>
              </Card>
            ))}
          </div>
          <p className="ui-meta mb-4 leading-relaxed">
            {stopped
              ? <>The scan of <span className="font-mono">{scannedTarget}</span> was stopped. The {fmt(results.length)} addresses
                  it checked are now tracked in inventory; the rest were not scanned.</>
              : <>All {fmt(results.length)} addresses in <span className="font-mono">{scannedTarget}</span> are now
                  tracked in inventory.</>}
            {' '}The poller re-checks unknown addresses every 30 seconds and promotes them to{' '}
            <span style={{ color: 'var(--success)' }}>online</span> automatically once they respond.
          </p>
          {status?.csv_fields && (
            <p className="ui-meta mb-4">
              CSV columns: {fmt(status.csv_fields.updated || 0)} device{status.csv_fields.updated === 1 ? '' : 's'} updated
              {status.csv_fields.unknown_count > 0 && ` · ${fmt(status.csv_fields.unknown_count)} addresses not in inventory`}
              {status.csv_fields.error_count > 0 && ` · ${fmt(status.csv_fields.error_count)} rows with errors`}
              {status.csv_fields.errors?.length > 0 && ` (${status.csv_fields.errors.slice(0, 3).map((e) => `row ${e.row}: ${e.error}`).join('; ')})`}
            </p>
          )}
          {status?.grouped && (
            <p className="ui-meta mb-4">
              {groupName
                ? `All ${fmt(results.length)} addresses were placed in ${groupName}.`
                : `All ${fmt(results.length)} addresses were placed in the selected group.`}
              {status.grouped.moved > 0 && ` ${fmt(status.grouped.moved)} were moved from another group.`}
            </p>
          )}
          <div className="mb-3">
            <SegmentedControl
              ariaLabel="Show results"
              value={resultFilter}
              onChange={setResultFilter}
              items={[
                { key: 'responding', label: 'Responding', count: fmt(upCount) },
                { key: 'all', label: 'All addresses', count: fmt(results.length) },
              ]}
            />
          </div>
        </>
      )}

      {/* Results */}
      <TableContainer
        fill
        /* footer prop, not a child — children scroll, the footer must not. */
        footer={results.length > 0 ? (
          <TableFooter
            left={shown.length < filtered.length
              ? `Showing the first ${fmt(shown.length)} of ${fmt(filtered.length)} · the rest are in inventory`
              : `${fmt(results.length)} address${results.length !== 1 ? 'es' : ''} ${stopped ? 'checked' : 'scanned'}`}
            right={`${fmt(upCount)} responding · ${fmt(otherCount)} unknown`}
          />
        ) : null}
      >
        {loading ? (
          <TableSkeleton rows={6} columns={6} />
        ) : results.length === 0 && !scanning ? (
          <EmptyState
            icon={Radar}
            title="No discovery results yet"
            description="Enter an IP address, subnet or range above and run an active scan. Every address is added to inventory, optionally inside a group."
          />
        ) : results.length === 0 ? (
          <TableSkeleton rows={5} columns={6} />
        ) : filtered.length === 0 ? (
          <EmptyState
            icon={HelpCircle}
            title="No host responded"
            description="None of the scanned addresses answered a ping. Choose “All addresses” to see every one."
          />
        ) : (
          <table className="ui-table">
            <thead>
              <tr>
                <th style={{ width: 44 }} scope="col"><span className="sr-only">Result</span></th>
                <th scope="col">IP address</th>
                <th scope="col">Hostname</th>
                <th scope="col">Vendor</th>
                <th scope="col">Model</th>
                <th scope="col">Detail</th>
                {hasServices && <th scope="col">Services</th>}
              </tr>
            </thead>
            <tbody>
              {shown.map((r, i) => {
                const Icon = RESULT_ICON[r.status] || HelpCircle
                const tone = r.status === 'up' ? 'var(--success)' : r.status === 'error' ? 'var(--danger)' : 'var(--warning)'
                return (
                  <tr key={`${r.ip}-${i}`}>
                    <td><Icon size={15} style={{ color: tone }} aria-hidden="true" /></td>
                    <td className="ui-cell-primary ui-cell-mono">{r.ip}</td>
                    <td><Value>{r.hostname}</Value></td>
                    <td><Value>{r.vendor}</Value></td>
                    <td><Value>{r.model}</Value></td>
                    <td>
                      <span className="flex items-center gap-2">
                        <StatusBadge status={RESULT_STATUS[r.status] || 'unknown'} />
                        <span className="ui-meta truncate">{r.detail || ''}</span>
                      </span>
                    </td>
                    {hasServices && (
                      <td>
                        <span className="flex flex-wrap gap-1">
                          {(r.roles || []).map((x) => <Tag key={`r-${x}`} tone="accent">{x.replace(/_/g, ' ')}</Tag>)}
                          {(r.services || []).map((x) => <Tag key={x}>{x}</Tag>)}
                        </span>
                      </td>
                    )}
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </TableContainer>

      <ConfirmDialog
        open={confirmOpen}
        onClose={() => setConfirmOpen(false)}
        onConfirm={runScan}
        tone="primary"
        icon={Radar}
        title={`Scan ${fmt(plan.count || 0)} addresses?`}
        confirmLabel="Start scan"
        message={
          <>
            This scans <span className="font-mono">{plan.target}</span> and takes {estimate(plan.count || 0, concurrency)}.
            Every address is added to inventory: hosts that respond as devices, the rest as unknown
            addresses the poller keeps checking. You can stop the scan while it runs.
          </>
        }
      />
    </div>
  )
}

import { useState, useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import api from '../api'
import { Radar, CheckCircle2, XCircle, HelpCircle, Server, Loader2, ArrowRight } from 'lucide-react'
import {
  PageHeader, Button, Card, CardHeader, StatusBadge, TableContainer, TableFooter,
  Value, EmptyState, Callout, TableSkeleton, TextField, SelectField, useToast,
  friendlyError,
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

export default function Discovery() {
  const [subnet, setSubnet] = useState('192.168.1.0/24')
  const [credentialId, setCredentialId] = useState('')
  const [credentials, setCredentials] = useState([])
  const [results, setResults] = useState([])
  const [scanning, setScanning] = useState(false)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [scannedSubnet, setScannedSubnet] = useState('')
  const pollRef = useRef(null)
  const navigate = useNavigate()
  const toast = useToast()

  useEffect(() => {
    api.get('/credentials')
      .then((r) => setCredentials(r.data))
      .catch(() => {})
      .finally(() => setLoading(false))

    api.get('/discovery/scan/status').then((r) => {
      if (r.data.running) {
        setScanning(true)
        setSubnet(r.data.subnet || subnet)
        setScannedSubnet(r.data.subnet || subnet)
        startPolling()
      } else if (r.data.results_count > 0) {
        api.get('/discovery/scan/results').then((res) => setResults(res.data)).catch(() => {})
      }
    }).catch(() => {})

    return () => clearInterval(pollRef.current)
  }, [])

  const startPolling = () => {
    clearInterval(pollRef.current)
    pollRef.current = setInterval(async () => {
      try {
        const s = await api.get('/discovery/scan/status')
        if (!s.data.running) {
          clearInterval(pollRef.current)
          setScanning(false)
          const r = await api.get('/discovery/scan/results')
          setResults(r.data)
          const up = r.data.filter((x) => x.status === 'up').length
          toast.success('Discovery complete', `${up} of ${r.data.length} addresses responded.`)
        }
      } catch { /* keep polling; a transient failure is not fatal */ }
    }, 2000)
  }

  const runScan = async () => {
    setError('')
    setResults([])
    setScanning(true)
    setScannedSubnet(subnet)
    try {
      await api.post('/discovery/scan', {
        subnet,
        credential_id: credentialId ? Number(credentialId) : null,
      })
      startPolling()
    } catch (err) {
      setError(friendlyError(err, 'The discovery scan could not be started.'))
      setScanning(false)
    }
  }

  const upCount = results.filter((r) => r.status === 'up').length
  const otherCount = results.length - upCount
  const snmpCreds = credentials.filter((c) => c.type === 'snmp_v2c' || c.type === 'snmp_v3')

  return (
    <div className="anim-fade-up flex flex-col flex-1 min-h-0">
      <PageHeader
        title="Discovery"
        subtitle="Sweep a subnet for live hosts and fingerprint them over SNMP"
        actions={
          results.length > 0 && !scanning
            ? <Button icon={Server} iconRight={ArrowRight} onClick={() => navigate('/inventory')}>
                View in inventory
              </Button>
            : null
        }
      />

      {/* Scan configuration */}
      <Card className="p-5 mb-4">
        <CardHeader title="Scan configuration" />
        <div className="flex flex-wrap items-end gap-4 mt-4">
          <TextField
            label="Target subnet"
            required
            value={subnet}
            onChange={(e) => setSubnet(e.target.value)}
            placeholder="192.168.1.0/24"
            disabled={scanning}
            help="CIDR range to sweep. Every address in range is tracked afterwards."
            className="flex-1 min-w-[220px]"
          />
          <SelectField
            label="Credential profile"
            value={credentialId}
            onChange={(e) => setCredentialId(e.target.value)}
            disabled={scanning}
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
          <div className="pb-[22px]">
            <Button
              variant="primary"
              icon={Radar}
              onClick={runScan}
              loading={scanning}
              disabled={!subnet.trim()}
            >
              {scanning ? 'Scanning…' : 'Run active scan'}
            </Button>
          </div>
        </div>
        {error && <div className="mt-4"><Callout tone="danger" icon={XCircle}>{error}</Callout></div>}
      </Card>

      {/* In-progress state */}
      {scanning && (
        <Card className="p-4 mb-4" style={{ borderColor: 'var(--accent)' }}>
          <div className="flex items-center gap-3">
            <Loader2 size={18} className="animate-spin shrink-0" style={{ color: 'var(--accent-text)' }} aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <p className="text-[13px] font-medium" style={{ color: 'var(--text-primary)' }}>
                Scanning <span className="font-mono">{scannedSubnet || subnet}</span>
              </p>
              <p className="ui-meta">Pinging hosts and running SNMP fingerprinting. Results appear when the sweep finishes.</p>
            </div>
            <StatusBadge status="running" />
          </div>
          <div
            className="mt-3 rounded-full overflow-hidden"
            style={{ height: 3, background: 'var(--bg-hover)' }}
            role="progressbar"
            aria-label="Discovery scan in progress"
          >
            <div
              className="h-full anim-pulse"
              style={{ width: '100%', background: 'var(--accent)', opacity: 0.6 }}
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
              { label: 'Addresses scanned', value: results.length, color: 'var(--accent-text)', sub: scannedSubnet || subnet },
            ].map((s) => (
              <Card key={s.label} className="p-4">
                <p className="ui-eyebrow">{s.label}</p>
                <p className="ui-num font-semibold leading-none mt-2" style={{ fontSize: 24, color: s.color }}>
                  {s.value}
                </p>
                <p className="ui-meta mt-2 truncate font-mono">{s.sub}</p>
              </Card>
            ))}
          </div>
          <p className="ui-meta mb-4 leading-relaxed">
            All {results.length} addresses in <span className="font-mono">{scannedSubnet || subnet}</span> are now
            tracked in inventory. The poller re-checks unknown addresses every 30 seconds and promotes them to{' '}
            <span style={{ color: 'var(--success)' }}>online</span> automatically once they respond.
          </p>
        </>
      )}

      {/* Results */}
      <TableContainer
        fill
        /* footer prop, not a child — children scroll, the footer must not. */
        footer={results.length > 0 ? (
          <TableFooter
            left={`${results.length} address${results.length !== 1 ? 'es' : ''} scanned`}
            right={`${upCount} responding · ${otherCount} unknown`}
          />
        ) : null}
      >
        {loading ? (
          <TableSkeleton rows={6} columns={6} />
        ) : results.length === 0 && !scanning ? (
          <EmptyState
            icon={Radar}
            title="No discovery results yet"
            description="Enter a subnet above and run an active scan. Responding hosts are added to inventory automatically."
          />
        ) : results.length === 0 ? (
          <TableSkeleton rows={5} columns={6} />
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
              </tr>
            </thead>
            <tbody>
              {[...results]
                .sort((a) => (a.status === 'up' ? -1 : 1))
                .map((r, i) => {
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
                    </tr>
                  )
                })}
            </tbody>
          </table>
        )}
      </TableContainer>
    </div>
  )
}

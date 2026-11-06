import { deviceName } from '../utils/device'
import { useState, useEffect, useCallback, useRef, lazy, Suspense } from 'react'
import { useParams, useNavigate, useSearchParams } from 'react-router-dom'
import { AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts'
import api from '../api'
import { useRealtime } from '../context/RealtimeContext'
import { useAuth } from '../context/AuthContext'
import { hiddenFromUser } from '../utils/access'
import PageLoader from '../components/PageLoader'
import {
  PageHeader, Button, IconButton, Card, CardHeader, StatusBadge, Tag,
  Tabs, SegmentedControl, TableContainer, TableFooter, EmptyState,
  TableSkeleton, SearchInput,
} from '../components/ui'
import { fmtBytes, fmtDate, fmtPercent, fmtRelative, fmtUptime, orNA } from '../utils/format'
import { deviceTypeLabel } from '../components/topology/deviceTypes'
import {
  ArrowLeft, Cpu, MemoryStick, Clock, FileText, X,
  CheckCircle2, AlertCircle, TerminalSquare, HardDrive, Network, Activity,
  Maximize2, Minimize2, LineChart, Loader2, History, Globe,
} from 'lucide-react'
import ObjectHistory from '../components/audit/ObjectHistory'
import BandwidthPanel from '../components/device/BandwidthPanel'
import WebUiPanel from '../components/device/WebUiPanel'

/* Behind a tab the operator may never open, and large: the terminal ships
   xterm and its addons. Loading it on demand keeps the device page's own
   chunk to the charts it always renders. */
const SshTerminal = lazy(() => import('../components/SshTerminal'))

/* Small inline placeholder — these mount inside an already-rendered panel, so
   a full-page loader would be wrong here. */
function PanelFallback({ label }) {
  return (
    <div className="flex items-center justify-center gap-2 py-10 text-[12.5px]"
         style={{ color: 'var(--text-muted)' }}>
      <Loader2 size={15} className="animate-spin" aria-hidden="true" />
      {label}
    </div>
  )
}

const TIME_RANGES = [
  { key: '1h', label: '1H', hours: 1 },
  { key: '6h', label: '6H', hours: 6 },
  { key: '24h', label: '24H', hours: 24 },
  { key: '7d', label: '7D', hours: 168 },
]

const PROC_STATUS = { 1: 'running', 2: 'pending', 3: 'inactive', 4: 'error' }

function ChartTooltip({ active, payload, label }) {
  if (!active || !payload?.length) return null
  return (
    <div
      className="rounded-lg p-2.5 text-[11.5px]"
      style={{
        background: 'var(--bg-elevated)',
        border: '1px solid var(--border)',
        boxShadow: 'var(--elev-2)',
        color: 'var(--text-primary)',
      }}
    >
      <p className="ui-eyebrow mb-1">{label}</p>
      {payload.map((entry, i) => (
        <p key={i} className="ui-num" style={{ color: entry.color }}>
          {entry.name}: {Number(entry.value).toFixed(1)}%
        </p>
      ))}
    </div>
  )
}

// ── Utilisation panel used by the storage tab ────────────────────────────────
function UsageBar({ pct, isRam }) {
  const value = Math.min(Math.max(pct || 0, 0), 100)
  return (
    <div className="rounded-full overflow-hidden" style={{ height: 6, background: 'var(--bg-hover)' }}>
      <div
        className="h-full rounded-full"
        style={{
          width: `${value}%`,
          background: value > 90 ? 'var(--danger)' : value > 70 ? 'var(--warning)' : isRam ? 'var(--plum)' : 'var(--accent)',
          transition: 'width 400ms var(--ease)',
        }}
      />
    </div>
  )
}

export default function DeviceDetail() {
  const { id } = useParams()
  const navigate = useNavigate()
  const { deviceStatuses, latestMetrics } = useRealtime()
  const { token, user } = useAuth()
  const seesAlerts = !hiddenFromUser(user, '/alerts')

  const [device, setDevice] = useState(null)
  const [chartData, setChartData] = useState([])
  const [range, setRange] = useState('1h')
  /* Resolved once here so the chart fetch and the bandwidth panel share one
     definition of the selected window instead of each mapping the key. */
  const rangeHours = TIME_RANGES.find((r) => r.key === range)?.hours ?? 1
  const [loading, setLoading] = useState(true)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [searchParams] = useSearchParams()
  // The inventory's IP link opens this page directly on the Web UI tab.
  const [tab, setTab] = useState(searchParams.get('tab') === 'webui' ? 'webui' : 'metrics')
  const [deepData, setDeepData] = useState(null)
  const [deepLoading, setDeepLoading] = useState(false)
  const [deviceAlerts, setDeviceAlerts] = useState([])
  const [software, setSoftware] = useState([])
  const [swLoading, setSwLoading] = useState(false)
  const [swSearch, setSwSearch] = useState('')
  const [terminalMaximised, setTerminalMaximised] = useState(false)
  const sshPanelRef = useRef(null)

  useEffect(() => {
    api.get(`/devices/${id}`)
      .then((r) => setDevice(r.data))
      .catch(() => navigate('/inventory'))
      .finally(() => setLoading(false))
  }, [id, navigate])

  useEffect(() => {
    const hours = TIME_RANGES.find((r) => r.key === range)?.hours ?? 1
    const end = new Date().toISOString()
    const start = new Date(Date.now() - hours * 3600000).toISOString()
    /* Ask for just the series the charts plot. Requesting everything spent
       the row limit on per-interface and per-process rows that get discarded
       below, so a 7-day request returned the first few minutes of the
       window and every range rendered the same stale handful of points. */
    api.get('/metrics/historical', {
      params: {
        device_id: id,
        metric_names: 'cpu_utilization,memory_utilization',
        no_labels: true,
        start_time: start,
        end_time: end,
      },
    })
      .then((r) => {
        const grouped = {}
        for (const m of r.data) {
          const ts = new Date(m.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
          if (!grouped[ts]) grouped[ts] = { time: ts }
          grouped[ts][m.metric_name] = m.metric_value
        }
        setChartData(Object.values(grouped))
      })
      .catch(() => setChartData([]))
  }, [id, range])

  const loadDeep = useCallback(() => {
    setDeepLoading(true)
    return api.get(`/metrics/latest/${id}`)
      .then((r) => setDeepData(r.data))
      .catch(() => {})
      .finally(() => setDeepLoading(false))
  }, [id])

  /* The snapshot loads on mount, not only when a deep tab opens. The summary
     cards used to read the websocket feed alone, so a fresh page load showed
     "—" for CPU, memory and uptime until the next poll published -- over two
     minutes at the current cycle time, and forever if the socket dropped.
     Crossing into or out of a deep tab refreshes it. */
  const deepTab = ['interfaces', 'storage', 'processes'].includes(tab)
  useEffect(() => { loadDeep() }, [loadDeep, deepTab])

  /* Alerts already firing on this device. The page had no way to show that
     anything was wrong with the box it was describing. */
  useEffect(() => {
    if (!seesAlerts) return
    api.get('/alerts/active')
      .then((r) => setDeviceAlerts(r.data.filter((a) => a.device_id === Number(id))))
      .catch(() => setDeviceAlerts([]))
  }, [id, seesAlerts])

  useEffect(() => {
    if (tab === 'software') {
      setSwLoading(true)
      api.get(`/devices/${id}/software`)
        .then((r) => setSoftware(r.data))
        .catch(() => {})
        .finally(() => setSwLoading(false))
    }
  }, [tab, id])

  // The terminal sizes itself from its container and refits on window resize,
  // so toggling the maximised panel just needs to nudge that same event.
  const toggleTerminalSize = () => {
    setTerminalMaximised((v) => !v)
    setTimeout(() => window.dispatchEvent(new Event('resize')), 60)
  }

  useEffect(() => {
    if (!terminalMaximised) return
    const onKey = (e) => { if (e.key === 'Escape') toggleTerminalSize() }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [terminalMaximised])

  if (loading) return <PageLoader variant="device" />
  if (!device) return null

  const liveStatus = deviceStatuses[device.id] || device.status
  /* The polled snapshot is the floor; websocket pushes layer on top when
     they arrive. Either source alone leaves gaps -- the socket is empty
     until the next cycle, the snapshot ages between cycles. */
  const live = { ...(deepData?.aggregate || {}), ...(latestMetrics[device.id] || {}) }
  const polledAt = latestMetrics[device.id]?._timestamp || deepData?.polled_at || null
  const filteredSw = software.filter((s) =>
    s.software_name.toLowerCase().includes(swSearch.toLowerCase())
  )

  const tabs = [
    { key: 'metrics', label: 'Performance', icon: LineChart },
    { key: 'interfaces', label: 'Interfaces', icon: Network },
    { key: 'storage', label: 'Storage', icon: HardDrive },
    { key: 'processes', label: 'Processes', icon: Activity },
    { key: 'software', label: 'Software', icon: FileText },
    { key: 'ssh', label: 'SSH console', icon: TerminalSquare },
    { key: 'webui', label: 'Web UI', icon: Globe },
  ]

  /* " " is truthy, and an agent with sysLocation unset commonly answers
     with exactly that, so emptiness has to be tested after trimming. */
  const present = (v) => v !== null && v !== undefined && String(v).trim() !== ''

  const identity = [
    device.ip_address,
    device.vendor,
    device.model,
    device.location,
  ].filter(present).map((v) => String(v).trim()).join(' · ')

  /* Everything DeviceOut already returns. The page was showing four of these
     and dropping the rest, so the OS string visible in the inventory table
     disappeared on the device's own page.

     `absent` is what the row says when the field is empty. A bare "N/A"
     cannot distinguish "the agent does not report this" from "nobody has
     filled it in", and those have different fixes — one is a limit of the
     device, the other is a job for an operator. */
  const snmpOn = device.snmp_status === 'on'
  const facts = [
    { label: 'IP address', value: device.ip_address, mono: true },
    ...(device.display_name
      ? [{ label: 'Reported hostname', value: device.hostname, absent: 'Not reported' }]
      : []),
    { label: 'Operating system', value: device.os_info,
      absent: snmpOn ? 'Agent returned no sysDescr' : 'Needs SNMP' },
    { label: 'Vendor', value: device.vendor,
      absent: snmpOn ? 'Not named in sysDescr or sysObjectID' : 'Needs SNMP' },
    { label: 'Model', value: device.model,
      absent: snmpOn
        ? 'Not reported — this agent implements no ENTITY-MIB or vendor model object'
        : 'Needs SNMP' },
    { label: 'Device type', value: deviceTypeLabel(device.device_type), absent: 'Unclassified — set it on the network map' },
    { label: 'Location', value: device.location,
      absent: snmpOn ? 'sysLocation is empty on the device' : 'Not set' },
    { label: 'SNMP credential', value: device.credentials?.map((c) => c.name).join(', '),
      absent: 'None attached' },
    { label: 'Last polled', value: polledAt ? fmtRelative(polledAt) : null, absent: 'Never polled' },
    { label: 'First seen', value: device.created_at ? fmtDate(device.created_at) : null },
    { label: 'Record updated', value: device.updated_at ? fmtRelative(device.updated_at) : null },
  ]

  /* Facts the agent reported that have no column of their own — a
     FortiGate's serial and firmware, a printer's page count. Empty for an
     agent that answers only the standard MIBs, and the card is hidden then
     rather than rendered as an empty box. */
  const vendorFacts = Object.entries(device.attributes || {})

  /* Which MIB groups answered on the most recent poll. An empty tab and an
     agent that does not implement the MIB look identical otherwise, which is
     the single most common question this page gets asked. */
  const coverage = deepData ? [
    { label: 'Interfaces (IF-MIB)', ok: deepData.interfaces?.length > 0,
      hint: 'Standard on every agent. Nothing here means the community has a restricted view.' },
    { label: 'CPU', ok: live.cpu_utilization != null || deepData.cores?.length > 0,
      hint: 'Needs Host Resources (hrProcessorLoad) or the UCD-SNMP extensions.' },
    { label: 'Memory', ok: live.memory_utilization != null,
      hint: 'Needs UCD-SNMP memory OIDs or an hrStorage RAM row.' },
    { label: 'Storage (hrStorage)', ok: deepData.storage?.length > 0,
      hint: 'Part of Host Resources. Absent on Net-SNMP builds without the host module.' },
    { label: 'Processes (hrSWRun)', ok: deepData.processes?.length > 0,
      hint: 'Part of Host Resources. Sampled every tenth poll rather than every one, so it can read as absent for the first few minutes after a device is added.' },
  ] : []
  const missing = coverage.filter((c) => !c.ok)

  return (
    <>
      <div className="anim-fade-up">
        <PageHeader
          breadcrumbs={[{ label: 'Inventory', to: '/inventory' }, { label: deviceName(device) }]}
          title={deviceName(device)}
          subtitle={identity}
          leading={
            <IconButton
              icon={ArrowLeft}
              label="Back to inventory"
              onClick={() => navigate('/inventory')}
              className="mt-1"
            />
          }
          actions={
            <>
              <StatusBadge status={liveStatus || 'unknown'} size="lg" />
              <Tag tone={device.snmp_status === 'on' ? 'success' : 'neutral'}>
                SNMP {device.snmp_status === 'on' ? 'on' : 'off'}
              </Tag>
              {/* "What happened to this box?" is asked while looking at the
                  box. Routing it through the Audit section would mean
                  filtering the whole trail to get back to here. */}
              <Button
                size="sm"
                variant="ghost"
                icon={History}
                onClick={() => setHistoryOpen(true)}
              >
                History
              </Button>
            </>
          }
        />

        <ObjectHistory
          open={historyOpen}
          onClose={() => setHistoryOpen(false)}
          objectType="device"
          objectId={device.id}
          label={deviceName(device)}
        />

        <Tabs ariaLabel="Device sections" value={tab} onChange={setTab} items={tabs} className="mb-5" />

        {/* ── Performance ─────────────────────────────────────────────── */}
        {tab === 'metrics' && (
          <>
            <div className={`grid grid-cols-1 gap-3 mb-5 ${
              live.fg_session_count != null ? 'sm:grid-cols-4' : 'sm:grid-cols-3'
            }`}>
              {[
                {
                  label: 'CPU utilisation', icon: Cpu,
                  value: fmtPercent(live.cpu_utilization),
                  color: live.cpu_utilization > 80 ? 'var(--danger)' : undefined,
                },
                {
                  label: 'Memory utilisation', icon: MemoryStick,
                  value: fmtPercent(live.memory_utilization),
                  color: live.memory_utilization > 85 ? 'var(--danger)' : undefined,
                },
                {
                  // The metric is TimeTicks -- hundredths of a second, the
                  // unit both uptime OIDs are defined in -- so it converts
                  // to seconds before formatting. Rendering it as a fixed
                  // one-decimal day count showed anything under two and a
                  // half hours as "0.0 days", which is how a freshly
                  // enabled agent looked like a missing reading.
                  label: 'Uptime', icon: Clock,
                  value: fmtUptime(live.uptime != null ? Number(live.uptime) / 100 : null),
                },
                // Firewalls only: the headline number on a FortiGate, and
                // the one thing a generic CPU/memory pair cannot tell you.
                ...(live.fg_session_count != null ? [{
                  label: 'Active sessions', icon: Activity,
                  value: Number(live.fg_session_count).toLocaleString(),
                }] : []),
              ].map((m) => (
                <Card key={m.label} className="p-4">
                  <div className="flex items-center justify-between">
                    <span className="ui-eyebrow">{m.label}</span>
                    <m.icon size={15} style={{ color: 'var(--text-muted)' }} aria-hidden="true" />
                  </div>
                  <p
                    className="ui-num font-semibold leading-none mt-2.5"
                    style={{ fontSize: 24, color: m.color || 'var(--text-primary)' }}
                  >
                    {m.value}
                  </p>
                  <p className="ui-meta mt-2">
                    {polledAt ? `Polled ${fmtRelative(polledAt)}` : 'Awaiting first poll'}
                  </p>
                </Card>
              ))}
            </div>

            {deviceAlerts.length > 0 && (
              <Card className="p-5 mb-5">
                <CardHeader
                  title="Active alerts"
                  action={<StatusBadge tone="danger" dot={false} label={String(deviceAlerts.length)} />}
                />
                <ul className="mt-3 space-y-1.5">
                  {deviceAlerts.map((a) => (
                    <li key={a.id} className="flex items-start gap-2.5">
                      <AlertCircle
                        size={13} className="shrink-0 mt-0.5"
                        style={{ color: a.severity === 'critical' ? 'var(--danger)' : 'var(--warning)' }}
                        aria-hidden="true"
                      />
                      <StatusBadge
                        tone={a.severity === 'critical' ? 'danger' : 'warning'}
                        label={a.severity} dot={false}
                      />
                      <span className="flex-1 text-[12.5px]" style={{ color: 'var(--text-primary)' }}>
                        {a.message}
                      </span>
                      <span className="ui-meta ui-num shrink-0">{fmtRelative(a.triggered_at)}</span>
                    </li>
                  ))}
                </ul>
              </Card>
            )}

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 mb-5">
              <Card className="p-5">
                <CardHeader title="Device information" />
                <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-5 gap-y-2 items-baseline">
                  {facts.map((f) => (
                    <div key={f.label} className="contents">
                      <dt className="ui-meta whitespace-nowrap">{f.label}</dt>
                      <dd
                        className={`text-[12.5px] m-0 break-words ${f.mono ? 'ui-cell-mono' : ''}`}
                        style={{ color: present(f.value) ? 'var(--text-primary)' : 'var(--text-muted)' }}
                      >
                        {present(f.value)
                          ? String(f.value).trim()
                          : <span style={{ fontStyle: 'italic' }}>{f.absent || orNA(f.value)}</span>}
                      </dd>
                    </div>
                  ))}
                </dl>

                {/* Vendor MIB facts. Rendered inside the identity card
                    rather than beside it so a FortiGate's serial reads as
                    part of what this device *is*, not as a separate topic. */}
                {vendorFacts.length > 0 && (
                  <div className="mt-4 pt-4" style={{ borderTop: '1px solid var(--border)' }}>
                    <p className="ui-eyebrow mb-2.5">Reported by the device</p>
                    <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-2 items-baseline">
                      {vendorFacts.map(([label, value]) => (
                        <div key={label} className="contents">
                          <dt className="ui-meta whitespace-nowrap">{label}</dt>
                          <dd className="text-[12.5px] m-0 break-words" style={{ color: 'var(--text-primary)' }}>
                            {value}
                          </dd>
                        </div>
                      ))}
                    </dl>
                  </div>
                )}
              </Card>

              <Card className="p-5">
                <CardHeader
                  title="SNMP coverage"
                  action={deepData
                    ? <StatusBadge
                        tone={missing.length === 0 ? 'success' : 'warning'} dot={false}
                        label={missing.length === 0 ? 'complete' : `${missing.length} missing`}
                      />
                    : null}
                />
                {!deepData ? (
                  <p className="ui-meta mt-3">Awaiting the first poll for this device.</p>
                ) : (
                  <>
                    <ul className="mt-3 space-y-1.5">
                      {coverage.map((c) => (
                        <li key={c.label} className="flex items-start gap-2">
                          {c.ok
                            ? <CheckCircle2 size={13} className="shrink-0 mt-0.5" style={{ color: 'var(--success)' }} aria-hidden="true" />
                            : <X size={13} className="shrink-0 mt-0.5" style={{ color: 'var(--text-muted)' }} aria-hidden="true" />}
                          <span className="text-[12.5px]" style={{ color: c.ok ? 'var(--text-primary)' : 'var(--text-muted)' }}>
                            {c.label}
                          </span>
                        </li>
                      ))}
                    </ul>
                    {missing.length > 0 && (
                      <div className="mt-3.5 pt-3.5" style={{ borderTop: '1px solid var(--border)' }}>
                        <p className="ui-eyebrow mb-1.5">Why tabs may be empty</p>
                        {missing.map((c) => (
                          <p key={c.label} className="ui-meta m-0 mt-1">
                            <strong style={{ color: 'var(--text-primary)' }}>{c.label}:</strong> {c.hint}
                          </p>
                        ))}
                      </div>
                    )}
                  </>
                )}
              </Card>
            </div>

            {/* Vendor hardware readings. A FortiGate reports four die
                temperatures and a session count and nothing else numeric,
                so without this the box shows a CPU gauge and empty tabs. */}
            {deepData?.sensors?.length > 0 && (
              <Card className="p-5 mb-5">
                <CardHeader
                  title="Hardware sensors"
                  action={<span className="ui-meta">{deepData.sensors.length} reporting</span>}
                />
                <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mt-4">
                  {deepData.sensors.map((s) => (
                    <div key={s.sensor}>
                      <p className="ui-meta truncate" title={s.sensor}>{s.sensor}</p>
                      <p
                        className="ui-num font-semibold leading-none mt-1.5"
                        style={{
                          fontSize: 19,
                          color: s.value >= 80 ? 'var(--danger)'
                            : s.value >= 65 ? 'var(--warning)' : 'var(--text-primary)',
                        }}
                      >
                        {s.value.toFixed(1)}
                      </p>
                    </div>
                  ))}
                </div>
              </Card>
            )}

            {deepData?.cores?.length > 0 && (
              <Card className="p-5 mb-5">
                <CardHeader title="Per-core CPU" />
                <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-6 gap-3 mt-4">
                  {deepData.cores.map((c) => (
                    <div key={c.core}>
                      <div className="rounded-full overflow-hidden mb-1.5" style={{ height: 5, background: 'var(--bg-hover)' }}>
                        <div
                          className="h-full rounded-full"
                          style={{
                            width: `${Math.min(c.load, 100)}%`,
                            background: c.load > 80 ? 'var(--danger)' : c.load > 50 ? 'var(--warning)' : 'var(--accent)',
                          }}
                        />
                      </div>
                      <span className="ui-meta ui-num">Core {c.core} · {c.load.toFixed(0)}%</span>
                    </div>
                  ))}
                </div>
              </Card>
            )}

            <div className="flex items-center justify-between mb-3.5 gap-3 flex-wrap">
              <h2 className="ui-section-title">Historical performance</h2>
              <SegmentedControl
                ariaLabel="Chart time range"
                value={range}
                onChange={setRange}
                items={TIME_RANGES.map((r) => ({ key: r.key, label: r.label }))}
              />
            </div>

            {/* Throughput first: on a firewall or switch it is the
                reason anyone opened this tab, and CPU/memory are context
                for it rather than the other way round. */}
            <BandwidthPanel key={id} deviceId={id} hours={rangeHours} />

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {[
                { key: 'cpu_utilization', title: 'CPU utilisation', color: 'var(--accent-text)' },
                { key: 'memory_utilization', title: 'Memory utilisation', color: 'var(--plum)' },
              ].map((chart) => (
                <Card key={chart.key} className="p-5">
                  <CardHeader title={chart.title} />
                  {chartData.length === 0 ? (
                    <EmptyState
                      icon={LineChart}
                      title="No historical data"
                      description="Metrics appear once the poller has collected samples in this time range."
                      className="!py-10"
                    />
                  ) : (
                    <div className="mt-4">
                      <ResponsiveContainer width="100%" height={200}>
                        <AreaChart data={chartData} margin={{ top: 4, right: 6, left: -18, bottom: 0 }}>
                          <defs>
                            <linearGradient id={`fill-${chart.key}`} x1="0" y1="0" x2="0" y2="1">
                              <stop offset="0%" stopColor={chart.color} stopOpacity={0.22} />
                              <stop offset="100%" stopColor={chart.color} stopOpacity={0.02} />
                            </linearGradient>
                          </defs>
                          <CartesianGrid strokeDasharray="3 3" stroke="var(--chart-grid)" vertical={false} />
                          <XAxis
                            dataKey="time" tickLine={false} axisLine={false}
                            tick={{ fontSize: 10, fill: 'var(--text-muted)' }} minTickGap={24}
                          />
                          <YAxis
                            tickLine={false} axisLine={false} width={38}
                            tick={{ fontSize: 10, fill: 'var(--text-muted)' }} domain={[0, 100]}
                          />
                          <Tooltip content={<ChartTooltip />} cursor={{ stroke: 'var(--border)' }} />
                          <Area
                            type="monotone" dataKey={chart.key} name={chart.title}
                            stroke={chart.color} strokeWidth={1.8}
                            fill={`url(#fill-${chart.key})`}
                          />
                        </AreaChart>
                      </ResponsiveContainer>
                    </div>
                  )}
                </Card>
              ))}
            </div>
          </>
        )}

        {/* ── Interfaces ──────────────────────────────────────────────── */}
        {tab === 'interfaces' && (
          <TableContainer maxHeight="calc(100vh - 300px)">
            {deepLoading ? (
              <TableSkeleton rows={8} columns={6} />
            ) : !deepData?.interfaces?.length ? (
              <EmptyState
                icon={Network}
                title="No interface data"
                description="Interface counters are collected over SNMP. Ensure the device has an SNMP credential attached and has been polled."
              />
            ) : (
              <table className="ui-table">
                <thead>
                  <tr>
                    <th style={{ width: 60 }} scope="col">State</th>
                    <th scope="col">Interface</th>
                    <th style={{ textAlign: 'right' }} scope="col">Bytes in</th>
                    <th style={{ textAlign: 'right' }} scope="col">Bytes out</th>
                    <th style={{ textAlign: 'right' }} scope="col">Errors in</th>
                    <th style={{ textAlign: 'right' }} scope="col">Errors out</th>
                  </tr>
                </thead>
                <tbody>
                  {deepData.interfaces.map((iface, i) => (
                    <tr key={i}>
                      <td>
                        <StatusBadge
                          status={iface.if_oper_status === 1 ? 'up' : 'down'}
                          label={iface.if_oper_status === 1 ? 'Up' : 'Down'}
                        />
                      </td>
                      <td className="ui-cell-primary ui-cell-mono">{iface.name}</td>
                      <td className="ui-cell-mono ui-num" style={{ textAlign: 'right' }}>{fmtBytes(iface.if_in_bytes || 0)}</td>
                      <td className="ui-cell-mono ui-num" style={{ textAlign: 'right' }}>{fmtBytes(iface.if_out_bytes || 0)}</td>
                      <td className="ui-cell-mono ui-num" style={{ textAlign: 'right', color: iface.if_err_in ? 'var(--danger)' : undefined }}>
                        {iface.if_err_in || 0}
                      </td>
                      <td className="ui-cell-mono ui-num" style={{ textAlign: 'right', color: iface.if_err_out ? 'var(--danger)' : undefined }}>
                        {iface.if_err_out || 0}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {deepData?.interfaces?.length > 0 && (
              <TableFooter left={`${deepData.interfaces.length} interface${deepData.interfaces.length !== 1 ? 's' : ''}`} />
            )}
          </TableContainer>
        )}

        {/* ── Storage ─────────────────────────────────────────────────── */}
        {tab === 'storage' && (
          deepLoading ? (
            <PageLoader variant="device" size="tab" label="Loading storage" />
          ) : (
            <div className="space-y-3">
              {!deepData?.storage?.length ? (
                <Card className="p-0">
                  <EmptyState
                    icon={HardDrive}
                    title="No storage data"
                    description="Storage utilisation is collected over SNMP once the device has been polled."
                  />
                </Card>
              ) : deepData.storage.map((s, i) => {
                const pct = s.storage_used_pct || 0
                const isRam = s.type === 'ram'
                return (
                  <Card key={i} className="p-4">
                    <div className="flex items-center justify-between gap-3 mb-2.5">
                      <div className="flex items-center gap-2.5 min-w-0">
                        {isRam
                          ? <MemoryStick size={15} style={{ color: 'var(--plum)' }} aria-hidden="true" />
                          : <HardDrive size={15} style={{ color: 'var(--accent-text)' }} aria-hidden="true" />}
                        <span className="text-[13px] font-medium truncate" style={{ color: 'var(--text-primary)' }}>
                          {s.mount}
                        </span>
                        <Tag tone={isRam ? 'accent' : 'neutral'}>{s.type}</Tag>
                      </div>
                      <span className="ui-meta ui-num shrink-0">
                        {fmtBytes(s.storage_used_bytes || 0)} / {fmtBytes(s.storage_total_bytes || 0)}
                      </span>
                    </div>
                    <UsageBar pct={pct} isRam={isRam} />
                    <p className="ui-meta ui-num text-right mt-1.5">{pct.toFixed(1)}% used</p>
                  </Card>
                )
              })}

            </div>
          )
        )}

        {/* ── Processes ───────────────────────────────────────────────── */}
        {tab === 'processes' && (
          <TableContainer maxHeight="calc(100vh - 300px)">
            {deepLoading ? (
              <TableSkeleton rows={10} columns={5} dense />
            ) : !deepData?.processes?.length ? (
              <EmptyState
                icon={Activity}
                title="No process data"
                description="Process tables come from the host resources MIB and are sampled every tenth poll, not every one — on a device added in the last few minutes, check back shortly."
              />
            ) : (
              <table className="ui-table ui-table-dense">
                <thead>
                  <tr>
                    <th style={{ width: 90 }} scope="col">PID</th>
                    <th scope="col">Process</th>
                    <th style={{ textAlign: 'right', width: 140 }} scope="col">Memory (KB)</th>
                    <th style={{ textAlign: 'right', width: 130 }} scope="col">CPU time</th>
                    <th style={{ width: 120 }} scope="col">State</th>
                  </tr>
                </thead>
                <tbody>
                  {deepData.processes.map((p, i) => (
                    <tr key={i}>
                      <td className="ui-cell-mono ui-num" style={{ color: 'var(--text-muted)' }}>{p.pid}</td>
                      <td className="ui-cell-primary ui-cell-mono">{p.name}</td>
                      <td className="ui-cell-mono ui-num" style={{ textAlign: 'right' }}>
                        {(p.proc_mem_kb || 0).toLocaleString()}
                      </td>
                      <td className="ui-cell-mono ui-num" style={{ textAlign: 'right' }}>
                        {(p.proc_cpu_time || 0).toLocaleString()}
                      </td>
                      <td><StatusBadge status={PROC_STATUS[p.proc_status] || 'unknown'} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {deepData?.processes?.length > 0 && (
              <TableFooter left={`${deepData.processes.length} process${deepData.processes.length !== 1 ? 'es' : ''}`} />
            )}
          </TableContainer>
        )}

        {/* ── Software ────────────────────────────────────────────────── */}
        {tab === 'software' && (
          <>
            <div className="flex items-center gap-3 mb-3.5 flex-wrap">
              <SearchInput
                value={swSearch}
                onChange={setSwSearch}
                placeholder="Search installed packages…"
                className="flex-1 max-w-sm min-w-[220px]"
              />
              <span className="ui-meta ui-num">
                {filteredSw.length} of {software.length} package{software.length !== 1 ? 's' : ''}
              </span>
            </div>
            <TableContainer maxHeight="calc(100vh - 340px)">
              {swLoading ? (
                <TableSkeleton rows={10} columns={2} dense />
              ) : filteredSw.length === 0 ? (
                <EmptyState
                  icon={FileText}
                  title={software.length === 0 ? 'No software inventory' : 'No packages match your search'}
                  description={software.length === 0
                    ? 'The package list comes from the host resources MIB and is collected on the same cycle as the process table — every tenth poll. Nothing here means the agent does not expose it, or the device has not reached one of those cycles yet.'
                    : 'No installed package matches the current search term.'}
                  action={software.length > 0
                    ? <Button size="sm" onClick={() => setSwSearch('')}>Clear search</Button>
                    : null}
                />
              ) : (
                <table className="ui-table ui-table-dense">
                  <thead>
                    <tr>
                      <th scope="col">Package</th>
                      <th style={{ width: 180 }} scope="col">Discovered</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredSw.map((s) => (
                      <tr key={s.id}>
                        <td className="ui-cell-primary ui-cell-mono">{s.software_name}</td>
                        <td className="ui-num">{fmtDate(s.discovered_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </TableContainer>
          </>
        )}

        {/* ── SSH console ─────────────────────────────────────────────── */}
        {tab === 'ssh' && (
          <div
            ref={sshPanelRef}
            className="card-table overflow-hidden flex flex-col"
            style={terminalMaximised
              ? {
                position: 'fixed', inset: 12, zIndex: 90,
                boxShadow: 'var(--elev-3)', background: 'var(--bg-surface)',
              }
              : { height: 'calc(100vh - 250px)', minHeight: 420 }}
          >
            <div
              className="flex items-center justify-between gap-3 px-3.5 shrink-0"
              style={{ height: 40, borderBottom: '1px solid var(--border)', background: 'var(--bg-elevated)' }}
            >
              <div className="flex items-center gap-2.5 min-w-0">
                <TerminalSquare size={14} style={{ color: 'var(--accent-text)' }} aria-hidden="true" />
                <span className="text-[12px] font-mono truncate" style={{ color: 'var(--text-primary)' }}>
                  {deviceName(device)}
                </span>
                <span className="ui-meta font-mono">{device.ip_address}</span>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                <StatusBadge status={liveStatus || 'unknown'} />
                <IconButton
                  icon={terminalMaximised ? Minimize2 : Maximize2}
                  label={terminalMaximised ? 'Exit full screen (Esc)' : 'Full screen'}
                  onClick={toggleTerminalSize}
                  size="sm"
                />
              </div>
            </div>
            <div className="flex-1 min-h-0 p-2">
              <Suspense fallback={<PanelFallback label="Loading terminal…" />}>
                <SshTerminal
                  deviceId={device.id}
                  token={token}
                  savedCred={device.credentials?.find((c) => c.type === 'ssh') || null}
                />
              </Suspense>
            </div>
          </div>
        )}

        {/* ── Web UI ──────────────────────────────────────────────────── */}
        {tab === 'webui' && (
          <WebUiPanel
            ipAddress={device.ip_address}
            name={deviceName(device)}
            status={liveStatus}
          />
        )}
      </div>
    </>
  )
}

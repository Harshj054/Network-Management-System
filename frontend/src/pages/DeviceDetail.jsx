import { deviceName } from '../utils/device'
import { useState, useEffect, useCallback, useRef, lazy, Suspense } from 'react'
import { useParams, useNavigate, useSearchParams, useLocation } from 'react-router-dom'
import { ComposedChart, Area, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts'
import useBaselineBands, { useMemoBands } from '../components/baselines/useBaselineBands'
import api from '../api'
import { useRealtime } from '../context/RealtimeContext'
import { useAuth } from '../context/AuthContext'
import { hiddenFromUser } from '../utils/access'
import PageLoader from '../components/PageLoader'
import PolledByBadge from '../components/pollers/PolledByBadge'
import {
  PageHeader, Button, IconButton, Card, CardHeader, StatusBadge, Tag, Callout,
  Tabs, SegmentedControl, TableContainer, TableFooter, EmptyState,
  TableSkeleton, SearchInput, SeverityBadge, severityMeta,
} from '../components/ui'
import { fmtBytes, fmtDate, fmtPercent, fmtRelative, fmtUptime, orNA } from '../utils/format'
import { deviceTypeLabel } from '../components/topology/deviceTypes'
import {
  ArrowLeft, Cpu, MemoryStick, Clock, FileText, X,
  CheckCircle2, AlertCircle, TerminalSquare, HardDrive, Network, Activity,
  Maximize2, Minimize2, LineChart, Loader2, History, Globe, Timer, Gauge, Wrench, Target, Radio,
  LayoutPanelTop, Radar, Waypoints, Layers, Boxes,
} from 'lucide-react'
import CustomFieldsSection from '../components/device/CustomFieldsSection'
import ObjectHistory from '../components/audit/ObjectHistory'
import BandwidthPanel from '../components/device/BandwidthPanel'
import WebUiPanel from '../components/device/WebUiPanel'
import PollingPanel from '../components/polling/PollingPanel'
import DeviceThresholds, { AlarmBell } from '../components/thresholds/DeviceThresholds'
import { useMaintenance } from '../context/MaintenanceContext'
import WindowEditor from '../components/maintenance/WindowEditor'
import MaintenanceBadge from '../components/maintenance/MaintenanceBadge'
import { componentsText } from '../components/maintenance/maintenance'
import { fmtIst } from '../components/polling/polling'
import { TIME_RANGES, TIER_LABEL, findRange, fmtBucket, fmtTick, rangeParams } from '../utils/timeRange'

/* Behind a tab the operator may never open, and large: the terminal ships
   xterm and its addons. Loading it on demand keeps the device page's own
   chunk to the charts it always renders. */
const SshTerminal = lazy(() => import('../components/SshTerminal'))
const ReachabilityMonitor = lazy(() => import('../components/topology/ReachabilityMonitor'))
const DeviceSla = lazy(() => import('../components/sla/DeviceSla'))
const DevicePanel = lazy(() => import('../components/device/DevicePanel'))
const DeviceServices = lazy(() => import('../components/device/DeviceServices'))
const DeviceWanQos = lazy(() => import('../components/device/DeviceWanQos'))
const DeviceQosPolicies = lazy(() => import('../components/device/DeviceQosPolicies'))
const DeviceHardware = lazy(() => import('../components/device/DeviceHardware'))
const DeviceVirtual = lazy(() => import('../components/device/DeviceVirtual'))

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


const PROC_STATUS = { 1: 'running', 2: 'pending', 3: 'inactive', 4: 'error' }

function ChartTooltip({ active, payload, tier }) {
  if (!active || !payload?.length) return null
  const row = payload[0].payload
  const lines = payload.filter((e) => !/_(band|sigma|rhi|rlo)$/.test(String(e.dataKey)) && e.value != null)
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
      <p className="ui-eyebrow mb-1">{fmtBucket(row.t, tier)}</p>
      {lines.map((entry, i) => {
        const band = row[`${entry.dataKey}_band`]
        return (
          <p key={i} className="ui-num" style={{ color: entry.color }}>
            {entry.name}: {Number(entry.value).toFixed(1)}%
            {band && tier !== 'raw' && (
              <span style={{ color: 'var(--text-muted)' }}>
                {' '}(min {Number(band[0]).toFixed(1)} · max {Number(band[1]).toFixed(1)})
              </span>
            )}
          </p>
        )
      })}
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

/* Old tab keys -> the tab that now holds them. */
const DEVICE_TAB_OF = {
  panel: 'panelhw', hardware: 'panelhw',
  processes: 'procsvc', services: 'procsvc',
  wanqos: 'wanqos', qos: 'wanqos',
  ssh: 'remote', webui: 'remote',
  polling: 'monitoring', thresholds: 'monitoring', sla: 'monitoring',
}
const DEVICE_TABS = ['metrics', 'panelhw', 'interfaces', 'storage', 'procsvc', 'software', 'wanqos', 'virtual', 'remote', 'monitoring']

export default function DeviceDetail() {
  const { id } = useParams()
  const navigate = useNavigate()
  const { deviceStatuses, latestMetrics } = useRealtime()
  const { token, user } = useAuth()
  const { info: maintInfo } = useMaintenance()
  const [maintEditorOpen, setMaintEditorOpen] = useState(false)
  const [monitorOpen, setMonitorOpen] = useState(false)
  const seesAlerts = !hiddenFromUser(user, '/alerts')

  const [device, setDevice] = useState(null)
  const [chartData, setChartData] = useState([])
  const [chartTier, setChartTier] = useState('raw')
  const [range, setRange] = useState('1h')
  /* Resolved once here so the chart fetch and the bandwidth panel share one
     definition of the selected window instead of each mapping the key. */
  const rangeObj = findRange(range)
  /* Sigma baseline bands (Task 4.2) on the CPU and memory charts. */
  const bands = useBaselineBands(id, ['cpu_utilization', 'memory_utilization'], rangeObj.hours || 24)
  const bandedData = useMemoBands(chartData, bands)
  // The interface the Interfaces tab's "Traffic" link asked to chart.
  const [bwIface, setBwIface] = useState('')
  const [loading, setLoading] = useState(true)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [searchParams, setSearchParams] = useSearchParams()
  const location = useLocation()
  // ?view=full: opened from the inventory's "Open web UI", straight into full page.
  const webUiFullPage = searchParams.get('tab') === 'webui' && searchParams.get('view') === 'full'
  // The inventory's IP link opens this page directly on the Web UI tab.
  // Deep links: ?tab=webui, and the Phase 8 tabs other pages point at.
  /* Nine tabs (formerly fifteen): related sections share a tab and stack
     under headings. Every old ?tab= key still opens the tab that now holds
     it, scrolled to its section. */
  const [tab, setTabState] = useState(() => {
    const t = searchParams.get('tab')
    return DEVICE_TAB_OF[t] || (DEVICE_TABS.includes(t) ? t : 'metrics')
  })
  // Remote access: one of SSH console / Web UI open at a time; the closed one is
  // not mounted, so opening the tab never starts a Web UI session unasked.
  const [remotePane, setRemotePane] = useState(() => (searchParams.get('tab') === 'webui' ? 'webui' : 'ssh'))
  const [sectionWanted, setSectionWanted] = useState(() => searchParams.get('tab'))
  /* Go to an old section key ('thresholds', 'services', 'webui'...) or a tab. */
  const setTab = useCallback((k) => {
    setTabState(DEVICE_TAB_OF[k] || k)
    if (k === 'ssh' || k === 'webui') setRemotePane(k)
    setSectionWanted(DEVICE_TAB_OF[k] ? k : null)
  }, [])
  const [deepData, setDeepData] = useState(null)
  const [deepLoading, setDeepLoading] = useState(false)
  const [deviceAlerts, setDeviceAlerts] = useState([])
  const [software, setSoftware] = useState([])
  const [swLoading, setSwLoading] = useState(false)
  const [swSearch, setSwSearch] = useState('')
  const [terminalMaximised, setTerminalMaximised] = useState(false)
  const sshPanelRef = useRef(null)
  /* Phase 8.3: whether this device is a hypervisor host or a VM. */
  const [virtual, setVirtual] = useState(null)

  useEffect(() => {
    let live = true
    api.get(`/devices/${id}/virtual`)
      .then((r) => { if (live) setVirtual(r.data) })
      .catch(() => { if (live) setVirtual(null) })
    return () => { live = false }
  }, [id])

  useEffect(() => {
    api.get(`/devices/${id}`)
      .then((r) => setDevice(r.data))
      .catch(() => navigate('/inventory'))
      .finally(() => setLoading(false))
  }, [id, navigate])

  useEffect(() => {
    /* Summaries for Day/Week/Month/Year (5-minute, hourly, daily buckets,
       each with its min and max), one-minute buckets of raw samples for
       1H/6H. Device-level series only: label_hash '' is the unlabelled one. */
    const r = findRange(range)
    let cancelled = false
    api.get('/metrics/series', {
      params: { device_id: id, metrics: 'cpu_utilization,memory_utilization', ...rangeParams(r) },
    })
      .then((res) => {
        if (cancelled) return
        const byTime = {}
        for (const s of res.data.series) {
          if (s.label_hash !== '') continue
          for (const p of s.points) {
            const row = byTime[p.t] || (byTime[p.t] = { t: p.t, time: fmtTick(p.t, r.key) })
            row[s.metric] = p.avg
            row[`${s.metric}_band`] = [p.min, p.max]
          }
        }
        setChartTier(res.data.tier)
        setChartData(Object.values(byTime).sort((a, b) => (a.t < b.t ? -1 : 1)))
      })
      .catch(() => { if (!cancelled) setChartData([]) })
    return () => { cancelled = true }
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
  const deepTab = ['interfaces', 'storage', 'procsvc'].includes(tab)
  useEffect(() => { loadDeep() }, [loadDeep, deepTab])

  /* Alerts already firing on this device. The page had no way to show that
     anything was wrong with the box it was describing. */
  useEffect(() => {
    if (!seesAlerts) return
    // Children too: a device whose alarms are folded under a down parent
    // still has them, and this page is about the device.
    api.get('/alerts/active', { params: { device_id: id, include_children: true } })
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

  useEffect(() => {
    if (!sectionWanted || !DEVICE_TAB_OF[sectionWanted]) return undefined
    const t = setTimeout(() => document.getElementById(`dev-sec-${sectionWanted}`)?.scrollIntoView({ block: 'start' }), 350)
    return () => clearTimeout(t)
  }, [sectionWanted, tab])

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
  /* The worst open threshold alarm on one interface or mount, for the bells. */
  const alarmFor = (kind, name) => {
    let worst = null
    for (const a of deviceAlerts) {
      if (a.labels?.[kind] == null || String(a.labels[kind]) !== String(name)) continue
      if (!worst || severityMeta(a.severity).rank > severityMeta(worst.severity).rank) worst = a
    }
    return worst ? { severity: worst.severity, state: worst.state } : null
  }
  const filteredSw = software.filter((s) =>
    s.software_name.toLowerCase().includes(swSearch.toLowerCase())
  )

  const tabs = [
    { key: 'metrics', label: 'Performance', icon: LineChart },
    { key: 'panelhw', label: 'Panel & hardware', icon: LayoutPanelTop },
    { key: 'interfaces', label: 'Interfaces', icon: Network },
    { key: 'storage', label: 'Storage', icon: HardDrive },
    { key: 'procsvc', label: 'Processes & services', icon: Activity },
    { key: 'software', label: 'Software', icon: FileText },
    { key: 'wanqos', label: 'WAN QoS', icon: Waypoints },
    ...(virtual?.role ? [{ key: 'virtual', label: virtual.role === 'host' ? 'Virtual machines' : 'Virtual host', icon: Boxes }] : []),
    { key: 'remote', label: 'Remote access', icon: TerminalSquare },
    { key: 'monitoring', label: 'Monitoring', icon: Gauge },
  ]
  // Polling settings are for the people who run the estate; the API refuses
  // an auditor anyway, so that section is not offered.
  const canPollSettings = ['admin', 'operator'].includes(user?.role)
  /* Whether an old section is on screen: its own key, or the merged tab holding it. */
  const shows = (k) => DEVICE_TAB_OF[k] === tab
  const head = (k, label, Icon) => (
    <h2 id={`dev-sec-${k}`} className="ui-section-title mt-6 mb-3 inline-flex items-center gap-2 first:mt-0" style={{ fontSize: 14 }}>
      <Icon size={14} aria-hidden="true" /> {label}
    </h2>
  )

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
              <MaintenanceBadge deviceId={device.id} />
              <PolledByBadge deviceId={device.id} zone={device.zone} />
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
              <Button size="sm" variant="ghost" icon={Radio} onClick={() => setMonitorOpen(true)}>
                Monitor reachability
              </Button>
              {['admin', 'operator'].includes(user?.role) && (
                <Button size="sm" variant="ghost" icon={Wrench} onClick={() => setMaintEditorOpen(true)}>
                  Schedule maintenance
                </Button>
              )}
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

        {maintInfo(device.id)?.map((o) => {
          const paused = [o.suppress_polling && 'polling', o.suppress_alarms && 'alarms', o.pause_sla && 'SLA']
            .filter(Boolean).join('/')
          return (
            <Callout key={`${o.window_id}-${o.ends_at}`} tone="info" icon={Wrench} className="mb-4">
              In maintenance until {fmtIst(o.ends_at, false)} — {o.name}
              {paused ? `; ${paused} paused` : ''}
              {o.components?.length ? ` (${componentsText(o.components)})` : ''}
            </Callout>
          )
        })}

        {monitorOpen && (
          <Suspense fallback={null}>
            <ReachabilityMonitor device={device} onClose={() => setMonitorOpen(false)} />
          </Suspense>
        )}

        {maintEditorOpen && (
          <WindowEditor deviceIds={[String(device.id)]} user={user} onClose={() => setMaintEditorOpen(false)} />
        )}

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
                        style={{ color: severityMeta(a.severity).bar }}
                        aria-hidden="true"
                      />
                      <SeverityBadge severity={a.severity} />
                      {a.count > 1 && <span className="ui-meta ui-num">×{a.count}</span>}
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
                <CustomFieldsSection
                  device={device}
                  canEdit={['admin', 'operator'].includes(user?.role)}
                  onSaved={setDevice}
                />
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
            <BandwidthPanel key={`${id}|${bwIface}`} deviceId={id} range={rangeObj} initialIface={bwIface} />

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {[
                { key: 'cpu_utilization', title: 'CPU utilisation', color: 'var(--accent-text)' },
                { key: 'memory_utilization', title: 'Memory utilisation', color: 'var(--plum)' },
              ].map((chart) => (
                <Card key={chart.key} className="p-5">
                  <CardHeader
                    title={chart.title}
                    action={chartData.length > 0 && (chartTier !== 'raw' || bands[chart.key]) ? (
                      <span className="ui-meta">
                        {chartTier !== 'raw' ? `${TIER_LABEL[chartTier]} averages · band shows min–max` : ''}
                        {bands[chart.key] ? `${chartTier !== 'raw' ? ' · ' : ''}baseline ±${bands[chart.key].sigma_set}σ (${bands[chart.key].profile})` : ''}
                      </span>
                    ) : null}
                  />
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
                        <ComposedChart data={bandedData} margin={{ top: 4, right: 6, left: -18, bottom: 0 }}>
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
                          <Tooltip content={<ChartTooltip tier={chartTier} />} cursor={{ stroke: 'var(--border)' }} />
                          {chartTier !== 'raw' && (
                            <Area
                              type="monotone" dataKey={`${chart.key}_band`} name={`${chart.title} range`}
                              stroke="none" fill={chart.color} fillOpacity={0.12}
                              isAnimationActive={false} activeDot={false}
                            />
                          )}
                          <Area
                            type="monotone" dataKey={chart.key} name={chart.title}
                            stroke={chart.color} strokeWidth={1.8}
                            fill={`url(#fill-${chart.key})`}
                          />
                          {bands[chart.key] && (
                            <>
                              <Area type="stepAfter" dataKey={`${chart.key}_sigma`} name="Baseline band (set)"
                                    stroke="none" fill="var(--warning)" fillOpacity={0.10}
                                    isAnimationActive={false} activeDot={false} />
                              <Line type="stepAfter" dataKey={`${chart.key}_mean`} name="Baseline mean"
                                    stroke="var(--warning)" strokeWidth={1} dot={false} isAnimationActive={false} />
                              <Line type="stepAfter" dataKey={`${chart.key}_rhi`} name="Reset (upper)"
                                    stroke="var(--warning)" strokeWidth={1} strokeDasharray="4 3" dot={false}
                                    isAnimationActive={false} connectNulls />
                              <Line type="stepAfter" dataKey={`${chart.key}_rlo`} name="Reset (lower)"
                                    stroke="var(--warning)" strokeWidth={1} strokeDasharray="4 3" dot={false}
                                    isAnimationActive={false} connectNulls />
                            </>
                          )}
                        </ComposedChart>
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
                    <th style={{ width: 36 }} scope="col"><span className="sr-only">Alarm</span></th>
                    <th scope="col">Interface</th>
                    <th style={{ textAlign: 'right' }} scope="col">Bytes in</th>
                    <th style={{ textAlign: 'right' }} scope="col">Bytes out</th>
                    <th style={{ textAlign: 'right' }} scope="col">Errors in</th>
                    <th style={{ textAlign: 'right' }} scope="col">Errors out</th>
                    <th scope="col"><span className="sr-only">Traffic</span></th>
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
                      <td>
                        <button type="button" onClick={() => setTab('thresholds')} aria-label="Thresholds for this interface"
                                style={{ background: 'none', border: 0, cursor: 'pointer', padding: 0 }}>
                          <AlarmBell alarm={alarmFor('interface', iface.name)} />
                        </button>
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
                      <td style={{ textAlign: 'right' }}>
                        <Button
                          size="sm" variant="ghost" icon={Activity}
                          onClick={() => { setBwIface(iface.name); setRange('week'); setTab('metrics') }}
                        >
                          Traffic
                        </Button>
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
                        <button type="button" onClick={() => setTab('thresholds')} aria-label="Thresholds for this mount"
                                style={{ background: 'none', border: 0, cursor: 'pointer', padding: 0 }}>
                          <AlarmBell alarm={alarmFor('mount', s.mount)} />
                        </button>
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
        {shows('processes') && head('processes', 'Processes', Activity)}
        {shows('processes') && (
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
        {tab === 'remote' && (
          <div className="flex gap-2 mb-3" role="group" aria-label="Remote access">
            <Button variant={remotePane === 'ssh' ? 'primary' : 'secondary'} icon={TerminalSquare}
                    aria-expanded={remotePane === 'ssh'} onClick={() => setRemotePane('ssh')}>SSH console</Button>
            <Button variant={remotePane === 'webui' ? 'primary' : 'secondary'} icon={Globe}
                    aria-expanded={remotePane === 'webui'} onClick={() => setRemotePane('webui')}>Web UI</Button>
          </div>
        )}
        {tab === 'remote' && remotePane === 'ssh' && (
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
        {tab === 'remote' && remotePane === 'webui' && (
          <WebUiPanel
            key={device.id}
            deviceId={device.id}
            ipAddress={device.ip_address}
            name={deviceName(device)}
            status={liveStatus}
            startFullPage={webUiFullPage}
            onBack={webUiFullPage
              // Back to wherever the inventory was (its filters, scroll); a
              // pasted link has no history, so it goes to the inventory.
              ? () => (location.key !== 'default' ? navigate(-1) : navigate('/inventory'))
              : undefined}
            onFullPageExit={() => {
              if (!webUiFullPage) return
              // Leaving full page stays on this device; a reload must not re-enter it.
              const next = new URLSearchParams(searchParams)
              next.delete('view')
              setSearchParams(next, { replace: true })
            }}
          />
        )}

        {/* ── Polling ─────────────────────────────────────────────────── */}
        {shows('polling') && canPollSettings && head('polling', 'Polling', Timer)}
        {shows('polling') && canPollSettings && (
          <PollingPanel key={device.id} scopeType="device" scopeId={device.id} label={deviceName(device)} />
        )}

        {/* ── Thresholds ──────────────────────────────────────────────── */}
        {shows('thresholds') && head('thresholds', 'Thresholds', Gauge)}
        {shows('thresholds') && (
          <DeviceThresholds key={device.id} device={device} user={user} onDeviceChanged={setDevice} />
        )}

        {/* ── SLA ─────────────────────────────────────────────────────── */}
        {shows('panel') && head('panel', 'Panel', LayoutPanelTop)}
        {shows('panel') && (
          <Suspense fallback={<PanelFallback label="Loading the device panel…" />}>
            <DevicePanel deviceId={device.id} />
          </Suspense>
        )}

        {shows('services') && head('services', 'Services', Radar)}
        {shows('services') && (
          <Suspense fallback={<PanelFallback label="Loading services…" />}>
            <DeviceServices deviceId={device.id} canScan={['admin', 'operator'].includes(user?.role)} />
          </Suspense>
        )}

        {shows('wanqos') && head('wanqos', 'Probes', Waypoints)}
        {shows('wanqos') && (
          <Suspense fallback={<PanelFallback label="Loading WAN QoS probes…" />}>
            <DeviceWanQos key={device.id} deviceId={device.id} />
          </Suspense>
        )}

        {shows('qos') && head('qos', 'QoS policies', Layers)}
        {shows('qos') && (
          <Suspense fallback={<PanelFallback label="Loading QoS policies…" />}>
            <DeviceQosPolicies key={device.id} deviceId={device.id} />
          </Suspense>
        )}

        {shows('hardware') && head('hardware', 'Hardware', Cpu)}
        {shows('hardware') && (
          <Suspense fallback={<PanelFallback label="Loading the hardware inventory…" />}>
            <DeviceHardware key={device.id} deviceId={device.id} />
          </Suspense>
        )}

        {tab === 'virtual' && virtual?.role && (
          <Suspense fallback={<PanelFallback label="Loading the virtual estate…" />}>
            <DeviceVirtual data={virtual} />
          </Suspense>
        )}

        {shows('sla') && head('sla', 'SLA', Target)}
        {shows('sla') && (
          <Suspense fallback={<PanelFallback label="Loading service levels…" />}>
            <DeviceSla key={device.id} deviceId={device.id} />
          </Suspense>
        )}
      </div>
    </>
  )
}

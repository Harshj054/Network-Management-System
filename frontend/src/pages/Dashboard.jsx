import { useAuth } from '../context/AuthContext'
import GroupSelect from '../components/subnets/GroupSelect'
import useGroupScope, { groupParams } from '../components/subnets/useGroupScope'
import { useState, useEffect, useMemo, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import api from '../api'
import { useRealtime } from '../context/RealtimeContext'
import {
  PageHeader, Button, Card, CardHeader, StatusBadge, EmptyState,
  MetricSkeleton, PanelSkeleton, SegmentedControl, SeverityBadge, SEVERITY_META, severityMeta,
} from '../components/ui'
import { fmtClock, fmtRelative, fmtRate } from '../utils/format'
import AgentSetupPanel from '../components/dashboard/AgentSetupPanel'
import {
  StatTile, TrendChart, BarList, Donut, AlertVolume,
} from '../components/dashboard/analytics'
import {
  Activity, Server, Zap, Play, Square, AlertTriangle, Bell, Network,
  RefreshCw, Cpu, MemoryStick, HardDrive, ShieldCheck, FileCode2, Radar,
  ArrowUpRight, Gauge, Boxes, Wifi, LayoutGrid,
} from 'lucide-react'

/**
 * Operations overview.
 *
 * Everything here is computed by /api/dashboard/summary. The page used to
 * pull the whole device list and derive its numbers client-side, which
 * capped it at what the browser could be handed: no trends, no top-N, no
 * rates, because those need the whole metric history and the client only
 * ever had the current device rows.
 *
 * The page reports two populations, separately and labelled, because they
 * are not comparable. 18 devices answer SNMP and produce real telemetry;
 * 745 more have only ever answered a ping. Averaged together they produced
 * headline figures like "SNMP coverage 2%" that described the discovery
 * scanner's reach rather than the health of anything being monitored.
 */

const WINDOWS = [
  { key: 1, label: '1H' },
  { key: 6, label: '6H' },
  { key: 24, label: '24H' },
  { key: 168, label: '7D' },
]

const pct = (n) => (n == null ? '—' : `${Math.round(n)}%`)

/* Realtime values live in leaf components. If the page itself subscribed to
   the WebSocket, every poll_result would redraw all five charts and every
   panel; now only these small pieces re-render. */
function LiveStatTile({ mon, onClick }) {
  const { deviceStatuses } = useRealtime()
  const flips = Object.values(deviceStatuses || {})
  const down = flips.length ? flips.filter((s) => s === 'down').length : (mon.down ?? 0)
  return (
    <StatTile
      label="Under monitoring" value={mon.total ?? 0} icon={Server}
      sub={`${mon.up ?? 0} up · ${down} not reachable`}
      tone={down > 0 ? 'var(--warning)' : 'var(--text-primary)'}
      onClick={onClick}
    />
  )
}

function LiveNumber({ fallback }) {
  const { deviceStatuses } = useRealtime()
  const flips = Object.values(deviceStatuses || {})
  return flips.length ? flips.filter((s) => s === 'down').length : (fallback ?? 0)
}

function LiveAlertFeed({ recent }) {
  const { alerts } = useRealtime()
  const feed = (alerts?.length ? alerts : recent) ?? []
  return (
    <>
      {feed.length === 0 && <li className="ui-meta">Nothing firing right now.</li>}
      {feed.slice(0, 9).map((a) => (
        <li key={a.id ?? `${a.message}-${a.triggered_at}`} className="flex items-start gap-2.5">
          <AlertTriangle
            size={13} className="shrink-0 mt-0.5" aria-hidden="true"
            style={{ color: severityMeta(a.severity).bar }}
          />
          <span className="text-[12.5px] flex-1 min-w-0 truncate" style={{ color: 'var(--text-primary)' }}
            title={a.message}>
            {a.message}
          </span>
          <SeverityBadge severity={a.severity} />
          <span className="ui-meta ui-num shrink-0">{fmtRelative(a.triggered_at)}</span>
        </li>
      ))}
    </>
  )
}

export default function Dashboard() {
  const { user } = useAuth()
  const { groups, value: groupFilter, setValue: setGroupFilter } = useGroupScope('nms_dashboard_group', false)
  const navigate = useNavigate()

  const [summary, setSummary] = useState(null)
  const [health, setHealth] = useState(null)
  const [poller, setPoller] = useState({ running: false })
  const [hours, setHours] = useState(24)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [pollerBusy, setPollerBusy] = useState(false)
  const [lastRefresh, setLastRefresh] = useState(null)
  const [setupOpen, setSetupOpen] = useState(false)
  const [error, setError] = useState('')

  const fetchAll = useCallback(async ({ initial = false, window = hours, group = groupFilter } = {}) => {
    if (initial) setLoading(true)
    else setRefreshing(true)
    const [sRes, hRes, pRes] = await Promise.allSettled([
      api.get('/dashboard/summary', { params: { hours: window, ...groupParams(group) } }),
      api.get('/health'),
      api.get('/poller/status'),
    ])
    if (sRes.status === 'fulfilled') { setSummary(sRes.value.data); setError('') }
    else setError('Could not load dashboard data.')
    if (hRes.status === 'fulfilled') setHealth(hRes.value.data)
    if (pRes.status === 'fulfilled') setPoller(pRes.value.data)
    setLastRefresh(new Date())
    setLoading(false)
    setRefreshing(false)
  }, [hours, groupFilter])

  useEffect(() => {
    let cancelled = false
    Promise.allSettled([
      api.get('/dashboard/summary', { params: { hours: 24 } }),
      api.get('/health'),
      api.get('/poller/status'),
    ]).then(([sRes, hRes, pRes]) => {
      if (cancelled) return
      if (sRes.status === 'fulfilled') { setSummary(sRes.value.data); setError('') }
      else setError('Could not load dashboard data.')
      if (hRes.status === 'fulfilled') setHealth(hRes.value.data)
      if (pRes.status === 'fulfilled') setPoller(pRes.value.data)
      setLastRefresh(new Date())
      setLoading(false)
    })
    return () => { cancelled = true }
  }, [])

  const changeWindow = (next) => {
    setHours(next)
    fetchAll({ window: next })
  }

  /* The poller is normally owned by the supervisor script rather than by
     the API, and /start and /stop only reach one it spawned itself. The
     control is hidden in that case instead of offering a button that would
     silently do nothing. */
  const apiOwnsPoller = poller.owner !== 'external'

  const togglePoller = async () => {
    setPollerBusy(true)
    try {
      await api.post(poller.running ? '/poller/stop' : '/poller/start?interval=30')
    } catch { /* re-derived from /poller/status below */ }
    finally {
      setPollerBusy(false)
      const r = await api.get('/poller/status').catch(() => null)
      if (r) setPoller(r.data)
    }
  }

  const mon = summary?.monitored ?? {}
  const estate = summary?.estate ?? {}
  const alertCounts = summary?.alerts?.counts ?? {}
  const trend = summary?.trend ?? []
  const counts = summary?.counts ?? {}
  const compliance = summary?.compliance ?? {}

  const latest = trend.length ? trend[trend.length - 1] : null

  const topRows = useCallback((rows, key = 'value') =>
    (rows ?? []).map((r) => ({
      key: `${r.device_id}-${r.mount ?? ''}`,
      label: r.name,
      value: Number(r[key]),
      caption: r.mount,
      device_id: r.device_id,
    })), [])
  const cpuRows = useMemo(() => topRows(summary?.top?.cpu), [summary, topRows])
  const memoryRows = useMemo(() => topRows(summary?.top?.memory), [summary, topRows])
  const storageRows = useMemo(() => topRows(summary?.top?.storage), [summary, topRows])
  const pickDevice = useCallback((r) => navigate(`/inventory/${r.device_id}`), [navigate])

  const header = (
    <PageHeader
      title="Operations overview"
      subtitle={
        summary
          ? `${mon.total} device${mon.total === 1 ? '' : 's'} under SNMP monitoring · ${estate.total} discovered` +
            (lastRefresh ? ` · updated ${fmtClock(lastRefresh)}` : '')
          : 'Loading network posture…'
      }
      actions={
        <>
          <GroupSelect
            groups={groups}
            value={groupFilter}
            onChange={(next) => { setGroupFilter(next); fetchAll({ group: next }) }}
            hideWhenEmpty
          />
          <SegmentedControl
            ariaLabel="Analysis window"
            value={hours}
            onChange={changeWindow}
            items={WINDOWS}
          />
          <Button icon={LayoutGrid} onClick={() => navigate('/dashboards')} size="sm">
            All dashboards
          </Button>
          <Button icon={FileCode2} onClick={() => setSetupOpen(true)} size="sm">
            Setup scripts
          </Button>
          <Button icon={RefreshCw} onClick={() => fetchAll()} loading={refreshing} size="sm">
            Refresh
          </Button>
        </>
      }
      className="shrink-0"
    />
  )

  if (loading) {
    return (
      <div className="flex flex-col flex-1 min-h-0">
        {header}
        <div className="flex flex-col gap-4">
          <MetricSkeleton count={6} />
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
            <div className="lg:col-span-2"><PanelSkeleton rows={6} /></div>
            <PanelSkeleton rows={4} />
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="anim-fade-up flex flex-col gap-5">
      {header}

      {error && (
        <Card className="p-4" style={{ borderColor: 'var(--danger)' }}>
          <span className="text-[12.5px]" style={{ color: 'var(--danger)' }}>{error}</span>
        </Card>
      )}

      {/* ── Monitored estate ─────────────────────────────────────────── */}
      <section>
        <div className="dash-band">
          <span className="dash-band-title">Monitored</span>
          <span className="dash-band-note">devices whose SNMP agent answers</span>
        </div>

        <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3">
          <LiveStatTile mon={mon} onClick={() => navigate('/inventory')} />
          <StatTile
            label="Reporting" value={mon.reporting ?? 0} icon={Activity}
            sub={`of ${mon.total ?? 0} in the last hour`}
            tone={mon.reporting === mon.total ? 'var(--success)' : 'var(--warning)'}
            spark={trend} sparkKey="reporting"
          />
          <StatTile
            label="Avg CPU" value={pct(latest?.cpu)} icon={Cpu}
            sub={`across ${mon.reporting ?? 0} agents`}
            tone="var(--accent)" spark={trend} sparkKey="cpu"
          />
          <StatTile
            label="Avg memory" value={pct(latest?.memory)} icon={MemoryStick}
            sub={`across ${mon.reporting ?? 0} agents`}
            tone="#8B5CF6" spark={trend} sparkKey="memory"
          />
          <StatTile
            label="Open alerts" value={alertCounts.total ?? 0} icon={Bell}
            sub={[
              alertCounts.critical ? `${alertCounts.critical} critical` : 'none critical',
              alertCounts.major ? `${alertCounts.major} major` : null,
              alertCounts.minor ? `${alertCounts.minor} minor` : null,
              alertCounts.suppressed ? `+${alertCounts.suppressed} suppressed` : null,
            ].filter(Boolean).join(' · ')}
            tone={alertCounts.critical ? 'var(--danger)' : alertCounts.major ? SEVERITY_META.major.fg
              : alertCounts.total ? 'var(--warning)' : 'var(--success)'}
            onClick={() => navigate('/alerts')}
          />
          <StatTile
            label="Samples / hour" value={(summary?.poller?.samples_last_hour ?? 0).toLocaleString()}
            icon={Zap} sub={`${summary?.poller?.metric_kinds ?? 0} metric types`}
            tone="var(--text-primary)"
          />
        </div>
      </section>

      {/* ── Utilisation trend + composition ──────────────────────────── */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <Card className="p-5 xl:col-span-2">
          <CardHeader
            title="Utilisation and coverage"
            action={
              <span className="flex items-center gap-3.5 ui-meta">
                <span className="flex items-center gap-1.5">
                  <i style={{ width: 9, height: 2, background: 'var(--accent)', display: 'inline-block' }} /> CPU
                </span>
                <span className="flex items-center gap-1.5">
                  <i style={{ width: 9, height: 2, background: '#8B5CF6', display: 'inline-block' }} /> Memory
                </span>
                <span className="flex items-center gap-1.5">
                  <i style={{ width: 9, height: 2, background: 'var(--success)', display: 'inline-block' }} /> Reporting
                </span>
              </span>
            }
          />
          <div className="dash-chart mt-3">
            {trend.length === 0
              ? <EmptyState icon={Gauge} title="No samples in this window"
                  description="Widen the window, or check that the poller is running." />
              : <TrendChart data={trend} hours={hours} monitoredTotal={mon.total ?? 1} />}
          </div>
        </Card>

        <Card className="p-5">
          <CardHeader title="Composition" action={<span className="ui-meta">by role</span>} />
          <div className="mt-4">
            <Donut
              data={summary?.composition?.device_type ?? []}
              centreValue={mon.total ?? 0}
              centreLabel="monitored"
            />
          </div>
          <div className="mt-4 pt-4" style={{ borderTop: '1px solid var(--border)' }}>
            <p className="ui-eyebrow mb-2">Platform</p>
            <ul className="space-y-1.5 list-none p-0 m-0">
              {(summary?.composition?.platform ?? []).map((p) => (
                <li key={p.name} className="flex items-center gap-2.5">
                  <span className="text-[12px] flex-1 truncate" style={{ color: 'var(--text-secondary)' }}>
                    {p.name}
                  </span>
                  <span className="ui-num text-[12px] font-semibold" style={{ color: 'var(--text-primary)' }}>
                    {p.value}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        </Card>
      </div>

      {/* ── Top-N panels ─────────────────────────────────────────────── */}
      <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-4">
        <Card className="p-5">
          <CardHeader title="Busiest CPU" action={<Cpu size={14} style={{ color: 'var(--text-muted)' }} />} />
          <BarList rows={cpuRows} onPick={pickDevice} />
        </Card>
        <Card className="p-5">
          <CardHeader title="Highest memory" action={<MemoryStick size={14} style={{ color: 'var(--text-muted)' }} />} />
          <BarList rows={memoryRows} onPick={pickDevice} />
        </Card>
        <Card className="p-5">
          <CardHeader title="Fullest volumes" action={<HardDrive size={14} style={{ color: 'var(--text-muted)' }} />} />
          <BarList rows={storageRows} onPick={pickDevice} />
        </Card>
        <Card className="p-5">
          <CardHeader
            title="Busiest interfaces"
            action={<span className="ui-meta">15 min</span>}
          />
          {(summary?.throughput ?? []).length === 0 ? (
            <p className="ui-meta mt-3">No counter movement in the last 15 minutes.</p>
          ) : (
            <ul className="mt-3 space-y-2 list-none p-0 m-0">
              {summary.throughput.slice(0, 6).map((t) => (
                <li key={`${t.device_id}-${t.iface}`}>
                  <button
                    type="button"
                    className="dash-barrow"
                    style={{ gridTemplateColumns: 'minmax(0,1fr) auto', cursor: 'pointer' }}
                    onClick={() => navigate(`/inventory/${t.device_id}`)}
                  >
                    <span className="dash-barrow-name" title={`${t.name} · ${t.iface}`}>{t.name}</span>
                    <span className="ui-num text-[11px]" style={{ color: 'var(--text-secondary)' }}>
                      ↓{fmtRate(t.in_bps)} ↑{fmtRate(t.out_bps)}
                    </span>
                  </button>
                  <span className="dash-barrow-caption" title={t.iface}>{t.iface}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>

      {/* ── Alerts, compliance, discovered estate ────────────────────── */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
        <Card className="p-5 xl:col-span-2 flex flex-col">
          <CardHeader
            title="Alerts"
            action={
              <button
                type="button"
                className="flex items-center gap-1 ui-meta"
                style={{ color: 'var(--accent-text)', background: 'none', border: 0, cursor: 'pointer' }}
                onClick={() => navigate('/alerts')}
              >
                View all <ArrowUpRight size={11} aria-hidden="true" />
              </button>
            }
          />
          <div className="dash-chart-sm mt-3">
            {(summary?.alerts?.trend ?? []).length === 0
              ? <EmptyState icon={Bell} title="No alerts fired this week" />
              : <AlertVolume data={summary.alerts.trend} />}
          </div>
          <ul className="mt-4 pt-4 space-y-2 list-none p-0 m-0 flex-1" style={{ borderTop: '1px solid var(--border)' }}>
            <LiveAlertFeed recent={summary?.alerts?.recent} />
          </ul>
        </Card>

        <div className="flex flex-col gap-4">
          <Card className="p-5">
            <CardHeader
              title="Compliance"
              action={compliance.started_at
                ? <span className="ui-meta">{fmtRelative(compliance.started_at)}</span>
                : null}
            />
            {!compliance.id ? (
              <p className="ui-meta mt-3">No compliance run recorded yet.</p>
            ) : (
              <>
                <div className="flex items-end gap-5 mt-3">
                  <div>
                    <p className="ui-num font-semibold leading-none" style={{
                      fontSize: 28,
                      color: compliance.checks_failing > 0 ? 'var(--danger)' : 'var(--success)',
                    }}>
                      {compliance.checks_failing}
                    </p>
                    <p className="ui-meta mt-1">checks failing</p>
                  </div>
                  <div className="flex-1 grid grid-cols-3 gap-2 text-center">
                    {[
                      ['Pass', compliance.checks_passing, 'var(--success)'],
                      ['Warn', compliance.checks_warning, 'var(--warning)'],
                      ['Waived', compliance.checks_waived, 'var(--text-muted)'],
                    ].map(([l, v, c]) => (
                      <div key={l}>
                        <p className="ui-num text-[15px] font-semibold" style={{ color: c }}>{v}</p>
                        <p className="ui-eyebrow">{l}</p>
                      </div>
                    ))}
                  </div>
                </div>
                {compliance.critical > 0 && (
                  <p className="text-[12px] mt-3" style={{ color: 'var(--danger)' }}>
                    {compliance.critical} critical finding{compliance.critical === 1 ? '' : 's'} outstanding
                  </p>
                )}
                <p className="ui-meta mt-3">
                  {compliance.checks_evaluated} checks over {compliance.devices_evaluated} devices
                </p>
              </>
            )}
          </Card>

          <Card className="p-5">
            <div className="dash-band" style={{ marginBottom: 12 }}>
              <span className="dash-band-title">Discovered estate</span>
            </div>
            <div className="flex items-baseline gap-2">
              <span className="ui-num font-semibold leading-none" style={{ fontSize: 28, color: 'var(--text-primary)' }}>
                {estate.total ?? 0}
              </span>
              <span className="ui-meta">addresses seen by discovery</span>
            </div>
            {/* One bar rather than three numbers: the split is the point, and
                745 ping-only hosts against 18 monitored is the shape of it. */}
            <div className="flex h-1.5 rounded-full overflow-hidden mt-3.5" style={{ background: 'var(--bg-hover)' }}>
              <span style={{ width: `${((mon.total ?? 0) / (estate.total || 1)) * 100}%`, background: 'var(--success)' }} />
              <span style={{
                width: `${(Math.max((estate.up ?? 0) - (mon.total ?? 0), 0) / (estate.total || 1)) * 100}%`,
                background: 'var(--accent)',
              }} />
            </div>
            <ul className="mt-3.5 space-y-1.5 list-none p-0 m-0">
              {[
                ['SNMP monitored', mon.total, 'var(--success)'],
                ['Reachable, ping only', Math.max((estate.up ?? 0) - (mon.total ?? 0), 0), 'var(--accent)'],
                ['Not reachable', <LiveNumber fallback={estate.down} />, 'var(--text-muted)'],
              ].map(([l, v, c]) => (
                <li key={l} className="flex items-center gap-2.5">
                  <span className="shrink-0" style={{ width: 8, height: 8, borderRadius: 2, background: c }} />
                  <span className="text-[12px] flex-1" style={{ color: 'var(--text-secondary)' }}>{l}</span>
                  <span className="ui-num text-[12px] font-semibold" style={{ color: 'var(--text-primary)' }}>{v ?? 0}</span>
                </li>
              ))}
            </ul>
            <div className="grid grid-cols-3 gap-2 mt-4 pt-4 text-center" style={{ borderTop: '1px solid var(--border)' }}>
              {[
                [Network, counts.topology_links, 'Links', '/topology'],
                [Boxes, counts.software_rows, 'Software', null],
                [ShieldCheck, counts.credentials, 'Credentials', '/credentials'],
              ].map(([Icon, v, l, to]) => (
                <button
                  key={l} type="button" disabled={!to}
                  onClick={to ? () => navigate(to) : undefined}
                  className="bg-transparent border-0 p-0"
                  style={{ cursor: to ? 'pointer' : 'default' }}
                >
                  <Icon size={13} style={{ color: 'var(--text-muted)', margin: '0 auto 4px' }} aria-hidden="true" />
                  <p className="ui-num text-[14px] font-semibold" style={{ color: 'var(--text-primary)' }}>
                    {(v ?? 0).toLocaleString()}
                  </p>
                  <p className="ui-eyebrow">{l}</p>
                </button>
              ))}
            </div>
          </Card>
        </div>
      </div>

      {/* ── System status ────────────────────────────────────────────── */}
      <Card className="p-5">
        <CardHeader title="System status" />
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 mt-3">
          {[
            {
              icon: Activity, label: 'Backend API',
              ok: Boolean(health), detail: health ? 'Responding' : 'Unreachable',
            },
            {
              icon: Wifi, label: 'Database',
              ok: health?.database === 'connected', detail: health?.database ?? 'unknown',
            },
            {
              icon: Radar, label: 'SNMP poller',
              ok: Boolean(poller.running),
              detail: poller.running
                ? `pid ${poller.pid}${poller.owner === 'external' ? ' · supervisor' : ''}`
                : 'Stopped',
            },
            {
              icon: Zap, label: 'Last sample',
              ok: Boolean(summary?.poller?.last_sample_at),
              detail: summary?.poller?.last_sample_at
                ? fmtRelative(summary.poller.last_sample_at) : 'never',
            },
          ].map((s) => (
            <div key={s.label} className="flex items-center gap-3 px-3 py-2.5 rounded-lg"
              style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
              <s.icon size={15} style={{ color: s.ok ? 'var(--success)' : 'var(--text-muted)' }} aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <p className="text-[12.5px] font-medium m-0" style={{ color: 'var(--text-primary)' }}>{s.label}</p>
                <p className="ui-meta truncate">{s.detail}</p>
              </div>
              <StatusBadge tone={s.ok ? 'success' : 'neutral'} label={s.ok ? 'ok' : 'off'} dot />
            </div>
          ))}
        </div>
        {apiOwnsPoller && !user?.restricted && (
          <div className="flex items-center justify-between mt-4 pt-4" style={{ borderTop: '1px solid var(--border)' }}>
            <span className="ui-meta">
              The poller is managed by this API process.
            </span>
            <Button
              size="sm" loading={pollerBusy} onClick={togglePoller}
              icon={poller.running ? Square : Play}
              variant={poller.running ? 'secondary' : 'primary'}
            >
              {poller.running ? 'Stop poller' : 'Start poller'}
            </Button>
          </div>
        )}
      </Card>

      <AgentSetupPanel open={setupOpen} onClose={() => setSetupOpen(false)} />
    </div>
  )
}

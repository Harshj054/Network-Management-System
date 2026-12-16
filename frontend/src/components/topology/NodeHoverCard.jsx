import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { AlertTriangle, MousePointerClick } from 'lucide-react'
import api from '../../api'
import { fmtUptime } from '../../utils/format'
import { deviceTypeLabel } from './deviceTypes'
import DeviceIcon from './isoIcons'

/**
 * The card shown while the pointer rests on a device on the network map.
 *
 * Two layers, so it never waits on the network to appear:
 *  - identity and state, from the node's own data: instant;
 *  - live readings (CPU, memory, uptime, interfaces) for devices that answer
 *    SNMP, fetched once per hover and cached for a minute, so sweeping the
 *    pointer across a rack does not fire a request per pass.
 *
 * Rendered into <body> with fixed positioning beside the node's on-screen
 * box: the canvas clips its children and is transformed by the zoom.
 */

const CARD_W = 304
const GAP = 14
const LIVE_TTL_MS = 60_000
const liveCache = new Map() // device id -> { at, data }

const STATUS = {
  up: { label: 'Online', since: 'Online for' },
  down: { label: 'Offline', since: 'Offline for' },
  unknown: { label: 'Unknown', since: 'Unknown for' },
}

function summariseLive(res) {
  const agg = res?.aggregate || {}
  const ifaces = (res?.interfaces || []).filter((i) => i.if_oper_status != null)
  return {
    cpu: agg.cpu_utilization,
    memory: agg.memory_utilization,
    // hrSystemUptime / sysUpTime are in hundredths of a second.
    uptime: agg.uptime != null ? Number(agg.uptime) / 100 : null,
    ifUp: ifaces.filter((i) => Number(i.if_oper_status) === 1).length,
    ifTotal: ifaces.length,
    polledAt: res?.polled_at || null,
  }
}

function useLive(device, now) {
  const wanted = device.snmp_status === 'on'
  const cached = liveCache.get(device.id)
  const fresh = Boolean(cached && now - cached.at < LIVE_TTL_MS)
  const [state, setState] = useState(() => (fresh ? { id: device.id, data: cached.data } : null))

  useEffect(() => {
    if (!wanted || fresh) return undefined
    let cancelled = false
    api.get(`/metrics/latest/${device.id}`)
      .then((res) => {
        const data = summariseLive(res.data)
        liveCache.set(device.id, { at: Date.now(), data })
        if (!cancelled) setState({ id: device.id, data })
      })
      .catch(() => { if (!cancelled) setState({ id: device.id, data: null }) })
    return () => { cancelled = true }
  }, [device.id, wanted, fresh])

  if (!wanted) return { wanted: false }
  if (fresh) return { wanted: true, loading: false, data: cached.data }
  if (!state || state.id !== device.id) return { wanted: true, loading: true }
  return { wanted: true, loading: false, data: state.data }
}

function Meter({ label, value }) {
  const n = Number(value)
  const ok = Number.isFinite(n)
  const pct = ok ? Math.max(0, Math.min(100, n)) : 0
  const tone = !ok ? '' : pct >= 90 ? ' is-danger' : pct >= 75 ? ' is-warning' : ' is-ok'
  return (
    <div className="nhc-meter">
      <div className="nhc-meter-head">
        <span>{label}</span>
        <span className="nhc-num">{ok ? `${Math.round(n)}%` : '—'}</span>
      </div>
      <div className="nhc-meter-track"><div className={`nhc-meter-fill${tone}`} style={{ width: `${pct}%` }} /></div>
    </div>
  )
}

function Row({ k, children }) {
  if (children == null || children === '') return null
  return (
    <>
      <dt>{k}</dt>
      <dd title={typeof children === 'string' ? children : undefined}>{children}</dd>
    </>
  )
}

export default function NodeHoverCard({ device, anchor, links, alerts }) {
  const cardRef = useRef(null)
  const [pos, setPos] = useState(null)
  // Read once: the canvas mounts a fresh card for every hover.
  const [now] = useState(() => Date.now())
  const live = useLive(device, now)

  // Beside the node, on whichever side has room; kept inside the window.
  useLayoutEffect(() => {
    const el = cardRef.current
    if (!el || !anchor) return
    const h = el.offsetHeight
    const vw = window.innerWidth
    const vh = window.innerHeight
    let left = anchor.right + GAP
    if (left + CARD_W > vw - 8) left = anchor.left - GAP - CARD_W
    left = Math.max(8, Math.min(left, vw - CARD_W - 8))
    let top = anchor.top + anchor.height / 2 - h / 2
    top = Math.max(8, Math.min(top, vh - h - 8))
    setPos({ left, top })
  }, [anchor, live.loading])

  const status = STATUS[device.status] || STATUS.unknown
  const name = device.display_name || device.hostname
  const role = deviceTypeLabel(device.device_type)
  const sinceSeconds = device.state_since
    ? (now - new Date(device.state_since).getTime()) / 1000
    : null
  const hardware = [device.vendor, device.model].filter(Boolean).join(' ')
  const attrs = Object.entries(device.attributes || {}).slice(0, 2)
  const live_ = live.data

  return createPortal(
    <div
      ref={cardRef}
      className="nhc"
      role="tooltip"
      data-status={device.status || 'unknown'}
      style={{ width: CARD_W, left: pos?.left ?? -9999, top: pos?.top ?? -9999, opacity: pos ? 1 : 0 }}
    >
      <div className="nhc-head">
        <div className="nhc-icon"><DeviceIcon type={device.device_type} size={42} /></div>
        <div className="nhc-id">
          <div className={`nhc-name${name ? '' : ' is-ip'}`} title={name || device.ip_address}>{name || device.ip_address}</div>
          <div className="nhc-sub">
            {/* Without a name the IP is already the title; do not repeat it. */}
            {name && <span className="nhc-ip">{device.ip_address}</span>}
            {name && <span className="nhc-dot" aria-hidden="true">·</span>}
            <span>{role || 'No role assigned'}</span>
          </div>
        </div>
        <span className="nhc-status"><span className="nhc-status-dot" />{status.label}</span>
      </div>

      <dl className="nhc-grid">
        {sinceSeconds != null && sinceSeconds > 0
          ? <Row k={status.since}>{fmtUptime(sinceSeconds)}</Row>
          : device.status !== 'up' && <Row k="Last seen">Never responded</Row>}
        <Row k="Hardware">{hardware || null}</Row>
        <Row k="OS">{device.os_info || null}</Row>
        <Row k="Location">{device.location || null}</Row>
        {attrs.map(([k, v]) => <Row key={k} k={k}>{String(v)}</Row>)}
        <Row k="Monitoring">{device.snmp_status === 'on' ? 'SNMP + ping' : 'Ping only'}</Row>
        <Row k="Links on map">{String(links)}</Row>
      </dl>

      {live.wanted && (
        <div className="nhc-live">
          {live.loading ? (
            <div className="nhc-live-loading"><span className="nhc-shimmer" /><span className="nhc-shimmer" /></div>
          ) : live_ ? (
            <>
              <div className="nhc-meters">
                <Meter label="CPU" value={live_.cpu} />
                <Meter label="Memory" value={live_.memory} />
              </div>
              <div className="nhc-live-foot">
                {live_.uptime ? <span>Up {fmtUptime(live_.uptime)}</span> : null}
                {live_.ifTotal > 0 && <span>Interfaces {live_.ifUp}/{live_.ifTotal} up</span>}
                {!live_.uptime && !live_.ifTotal && live_.cpu == null && <span>No readings in the last hour</span>}
              </div>
            </>
          ) : (
            <div className="nhc-live-foot"><span>Live readings unavailable</span></div>
          )}
        </div>
      )}

      {alerts && alerts.count > 0 && (
        <div className={`nhc-alerts is-${alerts.worst}`}>
          <AlertTriangle size={13} aria-hidden="true" />
          <span>
            {alerts.count} active alert{alerts.count === 1 ? '' : 's'}
            {alerts.worst === 'critical' ? ' · critical' : ''}
          </span>
          <span className="nhc-alert-msg" title={alerts.latest}>{alerts.latest}</span>
        </div>
      )}

      <div className="nhc-foot">
        <MousePointerClick size={12} aria-hidden="true" />
        Click for Ping, Trace route and more
      </div>
    </div>,
    document.body,
  )
}

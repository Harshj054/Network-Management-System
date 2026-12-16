import { deviceName } from '../utils/device'
import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import {
  ReactFlow, Background, Controls, MiniMap, Panel,
  useNodesState, useEdgesState, addEdge, MarkerType,
  Handle, Position,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import { useNavigate } from 'react-router-dom'
import api from '../api'
import { useTheme } from '../context/ThemeContext'
import { Radar, Loader2, RefreshCw, Maximize2, Minimize2, Trash2, X, ExternalLink, WifiOff, Share2, PenLine, GitBranch, Network, Globe, CalendarClock } from 'lucide-react'
import { useAuth } from '../context/AuthContext'
import SuggestParentsModal from '../components/topology/SuggestParentsModal'
import PageLoader from '../components/PageLoader'
import { EmptyState, Tabs } from '../components/ui'
import DesignedCanvas from '../components/topology/DesignedCanvas'
import MoreBar from '../components/topology/MoreBar'
import { INITIAL_VISIBLE, VISIBLE_STEP, visibilityOrder } from '../components/topology/visibility'
import { STATUS_LABEL } from '../components/topology/status'
import { useMaintenance } from '../context/MaintenanceContext'
import GroupSelect from '../components/subnets/GroupSelect'
import TopologyLegend from '../components/topology/TopologyLegend'
import TopologySettings from '../components/topology/TopologySettings'
import MacSearch from '../components/topology/MacSearch'
import SubnetView from '../components/topology/SubnetView'
import GeoView from '../components/topology/GeoView'
import { LINK_LEGEND, fmtTime, linkStyle, protocolMeta, protocolOf } from '../components/topology/linkLegend'
import useGroupScope from '../components/subnets/useGroupScope'

// Which view the page opens on, mirroring nms_inventory_view. The designed
// map is the default: it is the one a person authors, so it leads.
const MODE_KEY = 'nms_topology_mode'

// ── NOC styles (injected once per session) ────────────────────────────────────
let _nocInjected = false
function ensureNocStyles() {
  if (_nocInjected) return
  _nocInjected = true
  const s = document.createElement('style')
  s.textContent = `
    /* The expanding pulse ring that used to mark an SNMP-polled device is
       gone: it scaled to 1.75x the card, which on the larger cards threw a
       translucent box across its neighbours, and the SNMP pill says the same
       thing without moving. */
    .noc-card {
      position: relative; z-index: 1;
      background: var(--bg-elevated);
      border: 1px solid var(--border);
      border-radius: 9px; overflow: hidden;
      display: flex; cursor: pointer;
      transition: box-shadow 0.15s, border-color 0.15s;
      /* The glow is part of the base rule, not an add-on, so every other
         state can re-state it and nothing silently drops it. --_gs/--_gf come
         from the status rules below and default to nothing. */
      box-shadow: 0 0 0 1px var(--_gf, transparent), 0 0 15px -3px var(--_gs, transparent);
    }
    .noc-card:hover  { border-color: var(--_ac); box-shadow: 0 0 0 1px var(--_gf, transparent), 0 0 19px -2px var(--_gs, transparent), var(--elev-2); }
    .noc-card.infra  { border-color: color-mix(in srgb, var(--_ac) 35%, var(--border)); }

    /* Reachability lights the whole card, not just the 12px beacon in its
       corner: at the zoom where a whole subnet fits on screen the beacon is
       sub-pixel, and the edge of the card is the only thing still readable.
       Declared after .infra so an unreachable switch reads as unreachable
       first and as infrastructure second. "unknown" stays unlit — nothing is
       being reported, so there is nothing to emit. */
    .noc-card[data-status="up"] {
      --_gs: var(--stat-up-soft); --_gf: var(--stat-up-faint);
      border-color: color-mix(in srgb, var(--stat-up) 45%, var(--border));
    }
    .noc-card[data-status="down"] {
      --_gs: var(--stat-down-soft); --_gf: var(--stat-down-faint);
      border-color: color-mix(in srgb, var(--stat-down) 60%, var(--border));
    }
    .noc-card.sel    { border-color: var(--_ac); box-shadow: 0 0 0 2px var(--_ac), 0 0 19px -2px var(--_gs, transparent), var(--elev-3); }
    /* The bar is reachability, in the same solid colours the network map
       fills its silhouettes with. The vendor keeps its own channel: the tag
       text, and the solid chip beside it that matches the legend. */
    .noc-bar         { width: 6px; flex-shrink: 0; background: var(--node-unknown-fill); }
    .noc-card[data-status="up"]   .noc-bar { background: var(--node-up-fill); }
    .noc-card[data-status="down"] .noc-bar { background: var(--node-down-fill); }
    .noc-card[data-status="maintenance"] {
      border-color: color-mix(in srgb, var(--plum) 55%, var(--border));
      border-style: dashed;
    }
    .noc-card[data-status="maintenance"] .noc-bar { background: var(--node-maint-fill); }
    .noc-body        { padding: 10px 13px; flex: 1; min-width: 0; }
    .noc-row         { display: flex; align-items: center; gap: 5px; margin-bottom: 3px; }
    .noc-vdot        { width: 8px; height: 8px; border-radius: 2px; flex-shrink: 0; background: var(--_ac); }
    .noc-vtag        { font: 700 9px/1 'Fira Code',monospace; letter-spacing: .14em; text-transform: uppercase; color: var(--_tc); }
    .noc-host        { font-size: 13.5px; font-weight: 600; color: var(--text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin: 0; line-height: 1.3; }
    .noc-host.lg     { font-size: 16px; }
    .noc-ip          { font: 11px/1.45 'Fira Code',monospace; color: var(--text-muted); }
    .noc-model       { font-size: 10.5px; color: var(--text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .noc-snmp-pill   { display:inline-block; margin-top:6px; padding:2px 7px; background:var(--accent-dim); color:var(--accent-text); font:700 9px/1.2 'Fira Code',monospace; letter-spacing:.1em; text-transform:uppercase; border-radius:4px; }

    /* The vendor palette below is tuned for dark cards. On the light theme the
       400-shade tag text drops to ~2:1 on a near-white card, so darken the
       vendor hue instead of shipping a second palette. */
    [data-theme="light"] .noc-vtag { color: color-mix(in srgb, var(--_ac) 82%, #000); }
  `
  document.head.appendChild(s)
}

// ── Vendor palette ────────────────────────────────────────────────────────────
const VENDOR = {
  Cisco:     { accent: '#3b82f6', text: '#60a5fa' },
  Juniper:   { accent: '#22c55e', text: '#4ade80' },
  Arista:    { accent: '#f59e0b', text: '#fbbf24' },
  Linux:     { accent: '#ec4899', text: '#f472b6' },
  Fortinet:  { accent: '#ef4444', text: '#f87171' },
  MikroTik:  { accent: '#6366f1', text: '#818cf8' },
  Microsoft: { accent: '#0ea5e9', text: '#38bdf8' },
  default:   { accent: '#8B8681', text: '#B5AFA8' },
}
// Manual links read as a quieter sibling of a discovered one, not as noise.
const MANUAL_LINK = '#7C756E'
const MODES = ['designed', 'discovered', 'subnets', 'geo']

// ── NOC Device Node ───────────────────────────────────────────────────────────
function DeviceNode({ data, selected }) {
  const c     = VENDOR[data.vendor] || VENDOR.default
  const infra = data._infra
  const snmp  = data.snmp_status === 'on'
  // A device in a maintenance window is not being polled, so its last
  // reachability is stale: say "maintenance" rather than up or down.
  const { info } = useMaintenance()
  const status = info(data.id) ? 'maintenance' : (data.status || 'unknown')

  return (
    <div style={{ position: 'relative', isolation: 'isolate' }}>
      <div
        className={`noc-card${infra ? ' infra' : ''}${selected ? ' sel' : ''}`}
        data-status={status}
        style={{ '--_ac': c.accent, '--_tc': c.text, minWidth: infra ? '215px' : '170px' }}
      >
        <div className="noc-bar" />
        <div className="noc-body">
          <div className="noc-row">
            <span className="noc-vdot" aria-hidden="true" />
            <span className="noc-vtag">{data.vendor || 'Unknown'}</span>
          </div>
          <p className={`noc-host${infra ? ' lg' : ''}`}>
            {deviceName(data)}
          </p>
          <div className="noc-ip">{data.ip_address}</div>
          {infra && data.model && <div className="noc-model">{data.model}</div>}
          {snmp && <span className="noc-snmp-pill">SNMP</span>}
        </div>
      </div>

      <Handle type="target" position={Position.Top}    style={{ background: c.accent, width: 6, height: 6, border: 'none' }} />
      <Handle type="source" position={Position.Bottom} style={{ background: c.accent, width: 6, height: 6, border: 'none' }} />
      <Handle type="target" position={Position.Left}  id="l" style={{ background: c.accent, width: 6, height: 6, border: 'none' }} />
      <Handle type="source" position={Position.Right} id="r" style={{ background: c.accent, width: 6, height: 6, border: 'none' }} />
    </div>
  )
}

const nodeTypes = { device: DeviceNode }

// ── Auto-layout ───────────────────────────────────────────────────────────────
function buildLayout(devices, links) {
  const linkCount = {}
  const neighbors = {}
  for (const l of links) {
    linkCount[l.source_device_id] = (linkCount[l.source_device_id] || 0) + 1
    linkCount[l.target_device_id] = (linkCount[l.target_device_id] || 0) + 1
    ;(neighbors[l.source_device_id] = neighbors[l.source_device_id] || []).push(l.target_device_id)
    ;(neighbors[l.target_device_id] = neighbors[l.target_device_id] || []).push(l.source_device_id)
  }

  const infraSet = new Set(
    devices.filter(d => d.snmp_status === 'on' || (linkCount[d.id] || 0) >= 4).map(d => d.id)
  )
  const infra     = devices.filter(d => infraSet.has(d.id))
  const endpoints = devices.filter(d => !infraSet.has(d.id))

  const INFRA_GAP = 330, INFRA_Y = 80
  const infraX0   = 100

  const pos = {}
  infra.forEach((d, i) => { pos[d.id] = { x: infraX0 + i * INFRA_GAP, y: INFRA_Y } })

  const groups = {}
  for (const d of endpoints) {
    const parent = (neighbors[d.id] || []).find(n => infraSet.has(n)) ?? infra[0]?.id
    if (parent != null) (groups[parent] = groups[parent] || []).push(d)
  }

  const COL = 200, ROW = 112
  for (const [pid, children] of Object.entries(groups)) {
    const pp   = pos[pid] || { x: infraX0, y: INFRA_Y }
    const cols = Math.max(1, Math.min(5, Math.ceil(Math.sqrt(children.length))))
    const sx   = pp.x - ((cols - 1) * COL) / 2
    children.forEach((d, i) => {
      pos[d.id] = { x: sx + (i % cols) * COL, y: pp.y + 230 + Math.floor(i / cols) * ROW }
    })
  }

  let ux = infraX0
  for (const d of devices) {
    if (!pos[d.id]) { pos[d.id] = { x: ux, y: INFRA_Y + 620 }; ux += 196 }
  }

  return devices.map(d => ({
    id:       String(d.id),
    type:     'device',
    position: pos[d.id],
    data:     { ...d, _infra: infraSet.has(d.id) },
  }))
}

// ── Edge builder ──────────────────────────────────────────────────────────────
// Colour says which protocol found the link, weight and dash how sure we are
// (Task 6.2); the legend overlay explains both.
function buildEdges(links) {
  return links.map(l => {
    const style = linkStyle(l)
    return {
      id:        `e-${l.id}`,
      source:    String(l.source_device_id),
      target:    String(l.target_device_id),
      type:      'default',
      animated:  false,
      label:     [l.source_interface, l.target_interface].filter(Boolean).join(' ↔ ') || undefined,
      markerEnd: { type: MarkerType.ArrowClosed, width: 10, height: 10, color: style.stroke },
      data:      { linkId: l.id, link: l },
      style,
      labelStyle:   { fontSize: 8, fill: 'var(--text-muted)' },
      labelBgStyle: { fill: 'var(--bg-elevated)', fillOpacity: 0.85 },
    }
  })
}

function LinkTooltip({ hover }) {
  const l = hover.link
  const meta = protocolMeta(protocolOf(l))
  const protos = l.evidence?.protocols?.length ? l.evidence.protocols : [protocolOf(l)]
  return (
    <div style={{
      position: 'fixed', left: hover.x + 12, top: hover.y + 12, zIndex: 60, pointerEvents: 'none',
      background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderLeft: `3px solid ${meta.color}`,
      borderRadius: 8, padding: '7px 10px', fontSize: 11.5, boxShadow: 'var(--elev-3)', maxWidth: 300,
    }}>
      <div style={{ fontWeight: 700, color: meta.color }}>
        {meta.label}{l.confidence != null ? ` · ${l.confidence}% confidence` : ''}
      </div>
      <div>Seen by: {protos.map((p) => protocolMeta(p).label).join(', ')}</div>
      {(l.source_interface || l.target_interface) && (
        <div>Ports: {l.source_interface || '?'} ↔ {l.target_interface || '?'}</div>
      )}
      {l.link_type !== 'manual' && (
        <div style={{ color: 'var(--text-muted)' }}>
          First seen {fmtTime(l.first_seen_at)}<br />Last seen {fmtTime(l.last_seen_at)}
        </div>
      )}
    </div>
  )
}

// ── Selected-node panel ───────────────────────────────────────────────────────
function NodePanel({ node, onClose, navigate }) {
  const d = node.data
  const c = VENDOR[d.vendor] || VENDOR.default

  const rows = [
    ['IP',     d.ip_address,             true ],
    ['Status', d.status    || '—',       false],
    ['SNMP',   d.snmp_status || '—',     false],
    d.model   ? ['Model', d.model,                false] : null,
    d.os_info ? ['OS',    d.os_info.slice(0, 30), false] : null,
  ].filter(Boolean)

  return (
    <div style={{
      background:   'var(--bg-elevated)',
      border:       '1px solid var(--border)',
      borderLeft:   `3px solid ${c.accent}`,
      borderRadius: 10,
      padding:      '13px 15px',
      minWidth:     215,
      maxWidth:     255,
      boxShadow:    'var(--elev-3)',
    }}>
      <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 8, marginBottom: 10 }}>
        <div style={{ minWidth: 0 }}>
          <p style={{ fontFamily:"'Fira Code',monospace", fontSize: 7.5, letterSpacing: '.14em', textTransform: 'uppercase', color: c.text, margin: '0 0 3px', fontWeight: 700 }}>
            {d.vendor || 'Unknown'}
          </p>
          <p style={{ fontSize: 13, fontWeight: 700, color: 'var(--text-primary)', margin: 0, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
            {deviceName(d)}
          </p>
        </div>
        <button onClick={onClose} style={{ background: 'none', border: 'none', cursor: 'pointer', padding: 2, color: 'var(--text-muted)', flexShrink: 0, display: 'flex' }}>
          <X size={12} />
        </button>
      </div>

      {rows.map(([label, val, mono]) => (
        <div key={label} style={{ display: 'flex', gap: 8, marginBottom: 5, alignItems: 'baseline' }}>
          <span style={{ fontSize: 8.5, fontFamily:"'Fira Code',monospace", color: 'var(--text-muted)', letterSpacing: '.08em', textTransform: 'uppercase', width: 44, flexShrink: 0 }}>
            {label}
          </span>
          <span style={{ fontSize: mono ? 9.5 : 11, fontFamily: mono ? "'Fira Code',monospace" : 'inherit', color: 'var(--text-primary)', fontWeight: mono ? 400 : 500 }}>
            {val}
          </span>
        </div>
      ))}

      <button
        onClick={() => navigate(`/inventory/${d.id}`)}
        style={{
          marginTop: 10, width: '100%', padding: '6px 10px',
          background: 'var(--accent-dim)', color: 'var(--accent-text)',
          border: '1px solid var(--accent)', borderRadius: 6,
          fontSize: 11, fontWeight: 600, cursor: 'pointer',
          display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 5,
        }}
      >
        <ExternalLink size={11} /> View Device Details
      </button>
    </div>
  )
}

// ── Small UI atoms ────────────────────────────────────────────────────────────
function StatChip({ color, dot, children }) {
  return (
    <span style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 11, color, whiteSpace: 'nowrap' }}>
      {dot && <span style={{ width: 6, height: 6, borderRadius: '50%', background: color, display: 'inline-block', flexShrink: 0 }} />}
      {children}
    </span>
  )
}

function FilterBtn({ active, onClick, children }) {
  return (
    <button
      onClick={onClick}
      style={{
        padding: '5px 10px', borderRadius: 6, fontSize: 11, fontWeight: 500,
        cursor: 'pointer', transition: 'all .15s',
        background: active ? 'var(--accent-dim)' : 'transparent',
        color:      active ? 'var(--accent)'     : 'var(--text-muted)',
        border:     `1px solid ${active ? 'var(--accent)' : 'var(--border)'}`,
      }}
    >
      {children}
    </button>
  )
}

// ── Main page ─────────────────────────────────────────────────────────────────
export default function Topology() {
  const { info: maintInfo } = useMaintenance()
  const { theme } = useTheme()
  const isDark    = theme === 'dark'
  const accent    = '#FF6B2B'
  const navigate  = useNavigate()

  const [nodes, setNodes, onNodesChange] = useNodesState([])
  const [edges, setEdges, onEdgesChange] = useEdgesState([])

  const [selectedNode, setSelectedNode] = useState(null)
  const [selectedEdge, setSelectedEdge] = useState(null)

  const [onlineOnly,    setOnlineOnly]    = useState(true)
  const [connectedOnly, setConnectedOnly] = useState(true)

  const [initialLoading, setInitialLoading] = useState(true)
  const [discovering,    setDiscovering]    = useState(false)
  const [discoverResult, setDiscoverResult] = useState(null)
  const [fullscreen,     setFullscreen]     = useState(false)
  const [suggesting,     setSuggesting]     = useState(false)
  const { user } = useAuth()
  const canSetParents = ['admin', 'operator'].includes(user?.role)

  const [stats, setStats] = useState({ total: 0, online: 0, shown: 0, links: 0 })

  const { groups: subnetGroups, value: subnet, setValue: setSubnet, scopeIds, pending: subnetPending } = useGroupScope('nms_topology_subnet')

  // The canvas opens on a slice of the graph. Fewer devices means fitView can
  // settle at a zoom where a card's hostname and vendor are readable, which is
  // not true of a 700-node fit.
  const [limit, setLimit] = useState(INITIAL_VISIBLE)
  const [flow, setFlow] = useState(null)

  // Everything that passed the filters, before the budget. Held raw rather
  // than as React Flow nodes because the slice has to be taken *before*
  // `buildLayout` runs: laying out all 764 and then hiding 740 of them leaves
  // the survivors scattered over the full canvas, and the fit zooms back out
  // to hold the empty space between them.
  const [graph, setGraph] = useState({ devices: [], links: [] })

  const order = useMemo(() => visibilityOrder(
    graph.devices.map((d) => ({ id: String(d.id) })),
    graph.links.map((l) => ({
      source: String(l.source_device_id),
      target: String(l.target_device_id),
    })),
  ), [graph])

  const shown = useMemo(() => {
    if (limit >= graph.devices.length) return graph
    const ids = new Set(order.slice(0, limit))
    return {
      devices: graph.devices.filter((d) => ids.has(String(d.id))),
      links: graph.links.filter((l) => (
        ids.has(String(l.source_device_id)) && ids.has(String(l.target_device_id))
      )),
    }
  }, [graph, order, limit])

  // Lay out whatever is in scope. React Flow owns the nodes from here so that
  // dragging and selection keep working; nothing persists a position in this
  // view, so rebuilding on each slice costs nothing.
  useEffect(() => {
    setNodes(buildLayout(shown.devices, shown.links))
    setEdges(buildEdges(shown.links))
  }, [shown, setNodes, setEdges])

  const [minConfidence, setMinConfidence] = useState(0)
  const [hoverLink, setHoverLink] = useState(null)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const isAdmin = user?.role === 'admin'
  const canRunDiscovery = !user?.restricted || user?.role === 'auditor'
  const canEditSites = ['admin', 'operator'].includes(user?.role) && !user?.restricted

  const protoCounts = useMemo(() => {
    const c = {}
    for (const l of graph.links) { const p = protocolOf(l); c[p] = (c[p] || 0) + 1 }
    return c
  }, [graph.links])

  const [mode, setMode] = useState(() => {
    const m = localStorage.getItem(MODE_KEY)
    return MODES.includes(m) ? m : 'designed'
  })
  const changeMode = (next) => {
    setMode(next)
    localStorage.setItem(MODE_KEY, next)
  }

  const containerRef = useRef(null)
  const bootedRef    = useRef(false)

  useEffect(() => { ensureNocStyles() }, [])

  // Re-frame whenever the visible slice changes — on load, on a filter
  // toggle, and on "See more". Nothing here persists a camera position, so
  // unlike the designed canvas this view can refit freely.
  useEffect(() => {
    if (!flow || nodes.length === 0) return
    const t = setTimeout(
      () => flow.fitView({ padding: 0.12, maxZoom: 2.4, duration: 320 }),
      60,
    )
    return () => clearTimeout(t)
  }, [flow, nodes])

  // ── Data loading ──────────────────────────────────────────────────────────
  const load = useCallback(async (ol = true, co = true) => {
    try {
      const [devRes, linkRes] = await Promise.all([api.get('/devices'), api.get('/topology/links')])
      const inScope = scopeIds ? devRes.data.filter((d) => scopeIds.has(d.id)) : devRes.data
      let devices   = inScope
      // Manual links have no confidence and always show.
      const allLinks = linkRes.data.filter(l => l.confidence == null || l.confidence >= minConfidence)

      const onlineCount = devices.filter(d => d.status === 'up' || d.snmp_status === 'on').length

      // 1. Online filter
      if (ol) devices = devices.filter(d => d.status === 'up' || d.snmp_status === 'on')

      // 2. Only keep edges between visible devices
      const visibleIds = new Set(devices.map(d => d.id))
      const links = allLinks.filter(l => visibleIds.has(l.source_device_id) && visibleIds.has(l.target_device_id))

      // 3. Connected-only filter
      if (co) {
        const linked = new Set(links.flatMap(l => [l.source_device_id, l.target_device_id]))
        devices = devices.filter(d => linked.has(d.id))
      }

      setStats({ total: inScope.length, online: onlineCount, shown: devices.length, links: links.length })
      setGraph({ devices, links })
    } catch (e) {
      console.error('Topology load error', e)
    } finally {
      setInitialLoading(false)
    }
  }, [scopeIds, minConfidence])

  useEffect(() => {
    if (bootedRef.current || mode !== 'discovered' || subnetPending) return
    bootedRef.current = true
    load(true, true)
  }, [load, mode, subnetPending])

  useEffect(() => {
    if (bootedRef.current && !subnetPending) load(onlineOnly, connectedOnly)
  }, [onlineOnly, connectedOnly, scopeIds, subnetPending, minConfidence]) // eslint-disable-line react-hooks/exhaustive-deps

  // The administrator's default confidence floor seeds the slider, once.
  const confSeeded = useRef(false)
  useEffect(() => {
    if (mode !== 'discovered' || confSeeded.current) return
    confSeeded.current = true
    api.get('/topology/settings')
      .then((r) => { if (r.data.min_confidence) setMinConfidence(r.data.min_confidence) })
      .catch(() => {})
  }, [mode])

  // ── Fullscreen ────────────────────────────────────────────────────────────
  useEffect(() => {
    const h = () => setFullscreen(!!document.fullscreenElement)
    document.addEventListener('fullscreenchange', h)
    return () => document.removeEventListener('fullscreenchange', h)
  }, [])

  const toggleFullscreen = useCallback(async () => {
    if (!containerRef.current) return
    if (!document.fullscreenElement) await containerRef.current.requestFullscreen().catch(() => {})
    else await document.exitFullscreen().catch(() => {})
  }, [])

  // ── Discovery ─────────────────────────────────────────────────────────────
  const runDiscovery = async () => {
    setDiscovering(true); setDiscoverResult(null)
    try {
      const res = await api.post('/topology/discover')
      setDiscoverResult(res.data)
      load(onlineOnly, connectedOnly)
    } catch (err) {
      setDiscoverResult({ error: err.response?.data?.detail || 'Discovery failed' })
    } finally { setDiscovering(false) }
  }

  // ── Manual link ───────────────────────────────────────────────────────────
  const onConnect = useCallback(async (params) => {
    try {
      const res = await api.post('/topology/links', {
        source_device_id: Number(params.source),
        target_device_id: Number(params.target),
        link_type: 'manual',
      })
      setEdges(eds => addEdge({
        id: `e-${res.data.id}`, source: params.source, target: params.target,
        type: 'default', animated: false,
        markerEnd: { type: MarkerType.ArrowClosed, width: 10, height: 10, color: MANUAL_LINK },
        data: { linkId: res.data.id },
        style: { stroke: MANUAL_LINK, strokeDasharray: '5 4', opacity: 0.7 },
      }, eds))
    } catch {}
  }, [setEdges])

  const deleteEdge = useCallback(async () => {
    if (!selectedEdge?.data?.linkId) return
    try {
      await api.delete(`/topology/links/${selectedEdge.data.linkId}`)
      setEdges(eds => eds.filter(e => e.id !== selectedEdge.id))
      setSelectedEdge(null)
    } catch {}
  }, [selectedEdge, setEdges])

  const onNodeClick = useCallback((_e, node) => { setSelectedNode(node); setSelectedEdge(null)  }, [])
  const onEdgeClick = useCallback((_e, edge) => { setSelectedEdge(edge); setSelectedNode(null)  }, [])
  const onPaneClick = useCallback(() => { setSelectedNode(null); setSelectedEdge(null)           }, [])
  const onEdgeEnter = useCallback((e, edge) => setHoverLink({ x: e.clientX, y: e.clientY, link: edge.data?.link }), [])
  const onEdgeLeave = useCallback(() => setHoverLink(null), [])

  if (initialLoading && mode === 'discovered') return <PageLoader variant="topology" />

  const hidden = stats.total - stats.shown

  return (
    <div ref={containerRef} className={`topo-page${fullscreen ? ' is-fullscreen' : ''}`}>
      {/* ── Header ───────────────────────────────────────────────────────────
          Title, view switch and controls share one strip. They used to be
          three stacked rows; on a 720px-tall screen that was a fifth of the
          page spent on chrome, and every pixel of it came out of the canvas. */}
      <div className="topo-head">
        <h1 className="topo-title">Network topology</h1>

        <Tabs
          ariaLabel="Topology view"
          value={mode}
          onChange={changeMode}
          items={[
            { key: 'designed', label: 'Network map', icon: PenLine },
            { key: 'discovered', label: 'Live discovery', icon: Share2 },
            { key: 'subnets', label: 'Subnets', icon: Network },
            { key: 'geo', label: 'Geo', icon: Globe },
          ]}
          className="topo-tabs"
        />

        {/* Controls */}
        <div className="topo-actions">
          <GroupSelect
            groups={subnetGroups}
            value={subnet}
            onChange={(next) => { setSubnet(next); setLimit(INITIAL_VISIBLE) }}
          />

          {mode === 'discovered' && (
            <>
          <FilterBtn active={onlineOnly}    onClick={() => setOnlineOnly(v => !v)}>
            {onlineOnly ? '● Online only' : '○ All devices'}
          </FilterBtn>
          <FilterBtn active={connectedOnly} onClick={() => setConnectedOnly(v => !v)}>
            Connected only
          </FilterBtn>

          <div style={{ width: 1, height: 18, background: 'var(--border)', margin: '0 3px' }} />

          {selectedEdge && (
            <button onClick={deleteEdge} className="ui-btn ui-btn-sm ui-btn-danger">
              <Trash2 size={13} aria-hidden="true" /> Delete link
            </button>
          )}

          {discoverResult?.error && (
            <span style={{ fontSize: 11.5, color: 'var(--danger)' }}>{discoverResult.error}</span>
          )}
          {discoverResult && !discoverResult.error && (
            <span style={{ fontSize: 11.5, color: 'var(--success)' }}>
              {discoverResult.links ?? discoverResult.discovered ?? 0} links
              {discoverResult.created != null ? ` (${discoverResult.created} new)` : ''}
            </span>
          )}

          <MacSearch />
          <button onClick={() => setSettingsOpen(true)} className="ui-btn ui-btn-sm"
            title="Discovery schedule, age-out and map tiles">
            <CalendarClock size={13} aria-hidden="true" /> Schedule
          </button>

          <button
            onClick={runDiscovery}
            disabled={discovering}
            className="ui-btn ui-btn-sm ui-btn-primary"
          >
            {discovering
              ? <Loader2 size={13} className="animate-spin" aria-hidden="true" />
              : <Radar size={13} aria-hidden="true" />}
            {discovering ? 'Scanning…' : 'Auto-discover'}
          </button>

          {canSetParents && (
            <button
              onClick={() => setSuggesting(true)}
              className="ui-btn ui-btn-sm"
              title="Set each device's upstream parent from the discovered links, for alarm correlation"
            >
              <GitBranch size={13} aria-hidden="true" />
              Suggest parents
            </button>
          )}

          <button
            onClick={() => load(onlineOnly, connectedOnly)}
            className="ui-icon-btn ui-icon-btn-sm"
            aria-label="Refresh topology"
            title="Refresh topology"
          >
            <RefreshCw size={14} />
          </button>
            </>
          )}

          <button
            onClick={toggleFullscreen}
            className="ui-icon-btn ui-icon-btn-sm"
            aria-label={fullscreen ? 'Exit full screen' : 'Enter full screen'}
            title={fullscreen ? 'Exit full screen' : 'Enter full screen'}
          >
            {fullscreen ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
          </button>
        </div>
      </div>

      {mode === 'discovered' ? (
        <>
      {/* ── Stats + legend ─────────────────────────────────────────────────── */}
      <div className="topo-legend">
        <StatChip color="var(--success)" dot>{stats.online} online</StatChip>
        <StatChip color="var(--text-muted)">{stats.shown} matching</StatChip>
        <StatChip color="var(--text-muted)">{stats.links} links</StatChip>
        {hidden > 0 && <StatChip color="var(--danger)">{hidden} filtered</StatChip>}

        <div style={{ width: 1, height: 14, background: 'var(--border)', margin: '0 2px' }} />

        <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
          {['up', 'down', 'maintenance', 'unknown'].map(s => (
            <span key={s} style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: 10.5, color: 'var(--text-muted)' }}>
              <span className={`nstat-chip nstat-chip-${s}`} aria-hidden="true" />
              {STATUS_LABEL[s]}
            </span>
          ))}
        </div>

        <div style={{ width: 1, height: 14, background: 'var(--border)', margin: '0 2px' }} />

        <div style={{ display: 'flex', gap: 9, marginLeft: 4, flexWrap: 'wrap' }}>
          {Object.entries(VENDOR).filter(([k]) => k !== 'default').map(([v, c]) => (
            <span key={v} style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 8.5, fontFamily: "'Fira Code',monospace", letterSpacing: '.1em', textTransform: 'uppercase', color: c.text }}>
              <span style={{ width: 6, height: 6, borderRadius: '50%', background: c.accent, display: 'inline-block', flexShrink: 0 }} />
              {v}
            </span>
          ))}
        </div>
      </div>

      {/* ── Canvas ─────────────────────────────────────────────────────────── */}
      <div
        style={{ flex: 1, borderRadius: 11, overflow: 'hidden', border: '1px solid var(--border)', background: 'var(--bg-surface)', position: 'relative', minHeight: 0 }}
      >
        {nodes.length === 0 ? (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%' }}>
            <EmptyState
              icon={WifiOff}
              title={subnet && stats.total === 0 ? 'No devices in this group' : 'No devices match the current filters'}
              description={subnet && stats.total === 0
                ? 'Choose another group, or All groups.'
                : 'Disable the Online only or Connected only filters, or run auto-discovery to map links between assets.'}
              action={
                <div style={{ display: 'flex', gap: 8 }}>
                  {onlineOnly && (
                    <button className="ui-btn ui-btn-sm" onClick={() => setOnlineOnly(false)}>
                      Show all devices
                    </button>
                  )}
                  <button className="ui-btn ui-btn-sm ui-btn-primary" onClick={runDiscovery} disabled={discovering}>
                    <Radar size={13} aria-hidden="true" /> Auto-discover
                  </button>
                </div>
              }
            />
          </div>
        ) : (
          <ReactFlow
            nodes={nodes}
            edges={edges}
            onInit={setFlow}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onConnect={onConnect}
            onNodeClick={onNodeClick}
            onEdgeClick={onEdgeClick}
            onPaneClick={onPaneClick}
            onEdgeMouseEnter={onEdgeEnter}
            onEdgeMouseMove={onEdgeEnter}
            onEdgeMouseLeave={onEdgeLeave}
            nodeTypes={nodeTypes}
            fitView
            fitViewOptions={{ padding: 0.12, maxZoom: 2.4 }}
            // React Flow's 0.5 floor is above the zoom a few hundred nodes
            // need, so "fit" would silently crop instead of fitting. The
            // budget decides how large a node is; the floor only has to stay
            // out of the way when the user asks for everything.
            minZoom={0.08}
            connectionLineStyle={{ stroke: accent, strokeWidth: 2 }}
            proOptions={{ hideAttribution: true }}
            nodesDraggable={nodes.length <= 200}
            elementsSelectable={nodes.length <= 500}
            onlyRenderVisibleElements={nodes.length > 250}
          >
            <Background
              gap={24}
              size={1}
              color={isDark ? 'rgba(255,255,255,0.04)' : 'rgba(0,0,0,0.06)'}
            />
            {/* A row in the corner, with the minimap stacked above it: both
                default to bottom-right, where the minimap covered the buttons. */}
            <Controls
              position="bottom-right"
              orientation="horizontal"
              style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 8, overflow: 'hidden' }}
            />
            {nodes.length <= 300 && (
              <MiniMap
                nodeStrokeWidth={2}
                nodeColor={n => (maintInfo(n.data?.id)
                  ? 'var(--plum)'
                  : n.data?.status === 'down'
                  ? 'var(--stat-down)'
                  : (VENDOR[n.data?.vendor] || VENDOR.default).accent)}
                nodeBorderRadius={4}
                maskColor={isDark ? 'rgba(0,0,0,.6)' : 'rgba(0,0,0,.08)'}
                style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 8, marginBottom: 58 }}
              />
            )}

            <Panel position="top-left" style={{ margin: 10 }}>
              <TopologyLegend legend={LINK_LEGEND} counts={protoCounts}
                minConfidence={minConfidence} onMinConfidence={setMinConfidence} />
            </Panel>

            {/* Node info panel */}
            {selectedNode && (
              <Panel position="bottom-left" style={{ margin: '0 0 12px 12px' }}>
                <NodePanel
                  node={selectedNode}
                  onClose={() => setSelectedNode(null)}
                  navigate={navigate}
                />
              </Panel>
            )}
          </ReactFlow>
        )}
      </div>

      {graph.devices.length > 0 && (
        <MoreBar
          shown={nodes.length}
          total={graph.devices.length}
          links={edges.length}
          step={VISIBLE_STEP}
          onMore={() => setLimit((l) => Math.max(l, nodes.length) + VISIBLE_STEP)}
          onAll={() => setLimit(graph.devices.length)}
          onLess={() => setLimit(INITIAL_VISIBLE)}
        />
      )}
        </>
      ) : mode === 'subnets' ? (
        <SubnetView scopeIds={scopeIds} isAdmin={isAdmin} />
      ) : mode === 'geo' ? (
        <GeoView scopeIds={scopeIds} canEdit={canEditSites} isAdmin={isAdmin} />
      ) : (
        <DesignedCanvas key={subnet} scopeIds={scopeIds} />
      )}
      {hoverLink?.link && mode === 'discovered' && <LinkTooltip hover={hoverLink} />}
      {suggesting && <SuggestParentsModal onClose={() => setSuggesting(false)} />}
      <TopologySettings open={settingsOpen} onClose={() => setSettingsOpen(false)}
        isAdmin={isAdmin} canRun={canRunDiscovery}
        onRan={() => load(onlineOnly, connectedOnly)} />
    </div>
  )
}

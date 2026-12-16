import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Globe, RefreshCw, X } from 'lucide-react'
import api from '../../api'
import { EmptyState } from '../ui'
import GeoMap from './GeoMap'
import { STATUS_COLOR } from './linkLegend'
import SitesPanel from './SitesPanel'

const KIND_COLOR = { wan: '#2563eb', mpls: '#7c3aed', vpn: '#0891b2', internet: '#64748b', fiber: '#16a34a', wireless: '#ca8a04', other: '#475569', derived: '#2563eb' }

/** Geographic topology view (Task 7.2). */
export default function GeoView({ scopeIds, canEdit, isAdmin }) {
  const [view, setView] = useState(null)
  const [error, setError] = useState(null)
  const [selected, setSelected] = useState(null)
  const [picking, setPicking] = useState(false)
  const [picked, setPicked] = useState(null)
  const [panel, setPanel] = useState('details')
  const [showDeviceLinks, setShowDeviceLinks] = useState(true)
  const mapRef = useRef(null)

  const [reload, setReload] = useState(0)
  const load = useCallback(() => setReload((n) => n + 1), [])
  useEffect(() => {
    let live = true
    api.get('/geo/view')
      .then((r) => { if (live) { setView(r.data); setError(null) } })
      .catch((e) => { if (live) setError(e.response?.data?.detail || 'Could not load the map') })
    return () => { live = false }
  }, [reload])

  const data = useMemo(() => {
    if (!view) return null
    const devices = scopeIds ? view.devices.filter((d) => scopeIds.has(d.id)) : view.devices
    const siteDevs = {}
    for (const d of devices) if (d.site_id) (siteDevs[d.site_id] = siteDevs[d.site_id] || []).push(d)
    const sites = view.sites.filter((s) => !scopeIds || siteDevs[s.id]?.length || !s.device_count)
    const siteById = Object.fromEntries(sites.map((s) => [s.id, s]))
    const points = []
    for (const s of sites) {
      if (s.latitude == null) continue
      points.push({ key: `s${s.id}`, kind: 'site', lat: s.latitude, lon: s.longitude, status: s.status,
        count: siteDevs[s.id]?.length ?? s.device_count,
        label: `${s.name}\n${s.up} up · ${s.down} down · ${s.unknown} unknown`, data: s })
    }
    for (const d of devices) {
      if (!d.own_coordinates) continue
      points.push({ key: `d${d.id}`, kind: 'device', lat: d.latitude, lon: d.longitude, status: d.status,
        label: `${d.label}\n${d.ip_address} · ${d.status}`, data: d })
    }
    const lines = []
    for (const l of view.site_links) {
      const a = siteById[l.site_a_id], b = siteById[l.site_b_id]
      if (!a || !b || a.latitude == null || b.latitude == null) continue
      lines.push({ key: `sl${l.site_a_id}-${l.site_b_id}`, a: { lat: a.latitude, lon: a.longitude },
        b: { lat: b.latitude, lon: b.longitude }, status: l.status, dashed: !l.manual,
        color: KIND_COLOR[l.kind] || KIND_COLOR.other, width: 2.6,
        label: `${a.name} ↔ ${b.name}\n${l.manual ? l.kind.toUpperCase() + (l.label ? ` · ${l.label}` : '') : 'Derived'}`
          + `${l.device_links ? `\n${l.device_links} device link(s)${l.protocols?.length ? ` · ${l.protocols.join(', ')}` : ''}` : ''}` })
    }
    if (showDeviceLinks) {
      const pos = Object.fromEntries(devices.map((d) => [d.id, d]))
      for (const l of view.device_links) {
        const a = pos[l.source], b = pos[l.target]
        if (!a || !b) continue
        lines.push({ key: `dl${l.source}-${l.target}`, a: { lat: a.latitude, lon: a.longitude },
          b: { lat: b.latitude, lon: b.longitude }, status: l.status, color: '#94a3b8', width: 1.2,
          label: `${a.label} ↔ ${b.label}\n${l.protocol || ''}` })
      }
    }
    return { devices, sites, siteDevs, points, lines }
  }, [view, scopeIds, showDeviceLinks])

  const onMapClick = (ll) => {
    if (picking) { setPicked(ll); setPicking(false) }
  }
  const armPick = () => { setPicking(true); setPanel('manage') }

  if (error && !view) return <EmptyState icon={Globe} title="Geo view unavailable" description={error} />
  if (!data) return <div style={{ padding: 20, color: 'var(--text-muted)' }}>Loading map…</div>

  const sel = selected?.kind === 'site' ? selected.data : null
  const selDev = selected?.kind === 'device' ? selected.data : null
  const tileUrl = view.tiles?.mode !== 'none' ? view.tiles?.url : null

  return (
    <div style={{ flex: 1, minHeight: 0, display: 'flex', gap: 10 }}>
      <div style={{ flex: 1, minWidth: 0, position: 'relative', borderRadius: 11, overflow: 'hidden', border: '1px solid var(--border)' }}>
        <GeoMap ref={mapRef} tileUrl={tileUrl} attribution={view.tiles?.attribution}
          points={data.points} lines={data.lines} picking={picking}
          selectedKey={selected?.key} onPointClick={(p) => { setSelected(p); setPanel('details') }}
          onMapClick={onMapClick} />
        <div style={{
          position: 'absolute', left: 10, top: 10, background: 'var(--bg-elevated)', border: '1px solid var(--border)',
          borderRadius: 8, padding: '7px 10px', fontSize: 11, display: 'grid', gap: 3, boxShadow: 'var(--elev-2)',
        }}>
          {Object.entries({ up: 'All up', unknown: 'Unknown', down: 'Something down', empty: 'No devices' }).map(([k, v]) => (
            <span key={k} style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ width: 10, height: 10, borderRadius: '50%', background: STATUS_COLOR[k] }} />{v}
            </span>
          ))}
          <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <svg width="22" height="4"><line x1="0" y1="2" x2="22" y2="2" stroke="#2563eb" strokeWidth="2.4" /></svg>Site link
          </span>
          <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <svg width="22" height="4"><line x1="0" y1="2" x2="22" y2="2" stroke="#2563eb" strokeWidth="2.4" strokeDasharray="7 5" /></svg>Derived
          </span>
          <label style={{ display: 'flex', alignItems: 'center', gap: 5, marginTop: 2 }}>
            <input type="checkbox" checked={showDeviceLinks} onChange={(e) => setShowDeviceLinks(e.target.checked)} />
            Device links
          </label>
          {picking && <strong style={{ color: 'var(--accent-text)' }}>Click the map to choose a point</strong>}
        </div>
        {data.points.length === 0 && (
          <div style={{ position: 'absolute', left: '50%', top: '50%', transform: 'translate(-50%,-50%)', background: 'var(--bg-elevated)', padding: 16, borderRadius: 10, border: '1px solid var(--border)', maxWidth: 360, fontSize: 12.5 }}>
            <strong>Nothing on the map yet.</strong> Add sites with coordinates, place devices, or fill coordinates
            from device locations{canEdit ? ' in the panel on the right' : ''}.
            {view.unplaced_devices > 0 && <div style={{ color: 'var(--text-muted)', marginTop: 4 }}>{view.unplaced_devices} devices have no location.</div>}
          </div>
        )}
      </div>
      <aside style={{ width: 300, flexShrink: 0, border: '1px solid var(--border)', borderRadius: 11, background: 'var(--bg-surface)', padding: 12, overflow: 'auto' }}>
        <div style={{ display: 'flex', gap: 6, marginBottom: 10 }}>
          <button className={`ui-btn ui-btn-sm${panel === 'details' ? ' ui-btn-primary' : ''}`} onClick={() => setPanel('details')}>Details</button>
          <button className={`ui-btn ui-btn-sm${panel === 'manage' ? ' ui-btn-primary' : ''}`} onClick={() => setPanel('manage')}>
            {canEdit ? 'Sites & placement' : 'Sites'}
          </button>
          <span style={{ flex: 1 }} />
          <button className="ui-icon-btn ui-icon-btn-sm" onClick={load} aria-label="Refresh map"><RefreshCw size={14} /></button>
        </div>
        {panel === 'manage' ? (
          <SitesPanel view={view} onChanged={load} armPick={armPick} picked={picked} canEdit={canEdit} isAdmin={isAdmin} />
        ) : sel ? (
          <div style={{ fontSize: 12.5 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ width: 10, height: 10, borderRadius: '50%', background: STATUS_COLOR[sel.status] }} />
              <strong style={{ flex: 1 }}>{sel.name}</strong>
              <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => setSelected(null)} aria-label="Close"><X size={13} /></button>
            </div>
            {sel.address && <div style={{ color: 'var(--text-muted)' }}>{sel.address}</div>}
            <div style={{ color: 'var(--text-muted)', fontSize: 11 }}>{sel.latitude?.toFixed(5)}, {sel.longitude?.toFixed(5)}</div>
            <div style={{ margin: '8px 0' }}>{sel.up} up · {sel.down} down · {sel.unknown} unknown</div>
            {(data.siteDevs[sel.id] || []).sort((a, b) => (a.status === 'down' ? -1 : 1) - (b.status === 'down' ? -1 : 1)).map((d) => (
              <Link key={d.id} to={`/inventory/${d.id}`} style={{ display: 'flex', gap: 6, alignItems: 'center', padding: '3px 0', color: 'var(--text-primary)', textDecoration: 'none' }}>
                <span style={{ width: 8, height: 8, borderRadius: 2, background: STATUS_COLOR[d.status] || STATUS_COLOR.unknown }} />
                <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{d.label}</span>
                <span style={{ fontFamily: "'Fira Code',monospace", fontSize: 10.5, color: 'var(--text-muted)' }}>{d.ip_address}</span>
              </Link>
            ))}
          </div>
        ) : selDev ? (
          <div style={{ fontSize: 12.5 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span style={{ width: 10, height: 10, borderRadius: 2, background: STATUS_COLOR[selDev.status] }} />
              <strong style={{ flex: 1 }}>{selDev.label}</strong>
              <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => setSelected(null)} aria-label="Close"><X size={13} /></button>
            </div>
            <div>{selDev.ip_address} · {selDev.status}</div>
            <div style={{ color: 'var(--text-muted)', fontSize: 11 }}>{selDev.latitude.toFixed(5)}, {selDev.longitude.toFixed(5)}</div>
            <Link to={`/inventory/${selDev.id}`} className="ui-btn ui-btn-sm" style={{ marginTop: 8 }}>Open device</Link>
          </div>
        ) : (
          <div style={{ fontSize: 12.5, color: 'var(--text-muted)' }}>
            {data.sites.length} sites · {data.devices.length} placed devices
            {view.unplaced_devices > 0 && ` · ${view.unplaced_devices} without a location`}.
            <p>Click a site or device on the map for details. Clusters zoom in when clicked.</p>
          </div>
        )}
      </aside>
    </div>
  )
}

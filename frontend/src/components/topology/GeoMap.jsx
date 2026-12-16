import { useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react'
import { Crosshair, Minus, Plus } from 'lucide-react'
import { STATUS_COLOR } from './linkLegend'
import { basemapLevel, loadBasemap } from './basemap'

/* A small Web Mercator slippy map (Task 7.2) — no mapping library.
   Integer zoom levels, 256px tiles, wheel and button zoom around a point,
   drag to pan, fit to markers. Tiles are optional: without a tile URL it
   draws a bundled offline world map (country outlines) under a light
   latitude/longitude graticule, so it works with no network. */

const TILE = 256
const MIN_Z = 1
const MAX_Z = 18
const MAX_LAT = 85.05112878

const RANK = { down: 3, unknown: 2, up: 1, empty: 0 }

function project(lat, lon, z) {
  const s = TILE * 2 ** z
  const la = Math.max(-MAX_LAT, Math.min(MAX_LAT, lat)) * Math.PI / 180
  return {
    x: ((lon + 180) / 360) * s,
    y: ((1 - Math.log(Math.tan(la) + 1 / Math.cos(la)) / Math.PI) / 2) * s,
  }
}

function unproject(x, y, z) {
  const s = TILE * 2 ** z
  const lon = (x / s) * 360 - 180
  const n = Math.PI - (2 * Math.PI * y) / s
  const lat = (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)))
  return { lat, lon }
}

function gridStep(z) {
  if (z <= 2) return 30
  if (z <= 4) return 10
  if (z <= 6) return 5
  if (z <= 8) return 1
  if (z <= 11) return 0.5
  return 0.1
}

/**
 * props:
 *  tileUrl, attribution
 *  points: [{ key, lat, lon, status, count?, label, kind: 'site'|'device', data }]
 *  lines:  [{ key, a: {lat, lon}, b: {lat, lon}, status, dashed, label }]
 *  onPointClick(point), onMapClick({lat, lon}), picking (crosshair cursor)
 *  ref: { fit() }
 */
export default function GeoMap({ ref, tileUrl, attribution, points = [], lines = [], onPointClick, onMapClick, picking, selectedKey }) {
  const boxRef = useRef(null)
  const [size, setSize] = useState({ w: 800, h: 500 })
  const [view, setView] = useState({ lat: 20, lon: 0, z: 2 })
  const drag = useRef(null)
  const [dragging, setDragging] = useState(false)
  const [hover, setHover] = useState(null)
  const fittedRef = useRef(false)
  const [countries, setCountries] = useState(null)
  const level = basemapLevel(view.z)

  // Offline basemap. Always loaded: with tiles it sits underneath them, so a
  // missing or unreachable tile shows the outline map instead of a blank.
  useEffect(() => {
    let live = true
    loadBasemap(level).then((p) => { if (live) setCountries(p) }).catch(() => {})
    return () => { live = false }
  }, [level])

  useEffect(() => {
    const el = boxRef.current
    if (!el) return
    const ro = new ResizeObserver(([e]) => {
      const r = e.contentRect
      setSize({ w: Math.max(100, r.width), h: Math.max(100, r.height) })
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const centre = project(view.lat, view.lon, view.z)
  const origin = { x: centre.x - size.w / 2, y: centre.y - size.h / 2 }
  const toScreen = useCallback((lat, lon) => {
    const p = project(lat, lon, view.z)
    return { x: p.x - origin.x, y: p.y - origin.y }
  }, [view.z, origin.x, origin.y])

  const fit = useCallback(() => {
    if (!points.length) { setView({ lat: 20, lon: 0, z: 2 }); return }
    const lats = points.map((p) => p.lat), lons = points.map((p) => p.lon)
    const n = Math.max(...lats), s = Math.min(...lats), e = Math.max(...lons), w = Math.min(...lons)
    let z = MAX_Z - 4
    for (; z > MIN_Z; z--) {
      const a = project(n, w, z), b = project(s, e, z)
      if (b.x - a.x < size.w - 80 && b.y - a.y < size.h - 80) break
    }
    const a = project(n, w, z), b = project(s, e, z)
    const c = unproject((a.x + b.x) / 2, (a.y + b.y) / 2, z)
    setView({ lat: c.lat, lon: c.lon, z })
  }, [points, size.w, size.h])

  useImperativeHandle(ref, () => ({ fit, center: (lat, lon, z) => setView((v) => ({ lat, lon, z: z ?? Math.max(v.z, 12) })) }), [fit])

  // Fit once, the first time there is something to show.
  useEffect(() => {
    if (fittedRef.current || !points.length || size.w === 800) return
    fittedRef.current = true
    const t = setTimeout(fit, 0)
    return () => clearTimeout(t)
  }, [points.length, size.w, fit])

  const zoomAt = (dz, sx = size.w / 2, sy = size.h / 2) => {
    setView((v) => {
      const z = Math.max(MIN_Z, Math.min(MAX_Z, v.z + dz))
      if (z === v.z) return v
      const c = project(v.lat, v.lon, v.z)
      const o = { x: c.x - size.w / 2, y: c.y - size.h / 2 }
      const anchor = unproject(o.x + sx, o.y + sy, v.z)
      const a2 = project(anchor.lat, anchor.lon, z)
      const nc = unproject(a2.x - sx + size.w / 2, a2.y - sy + size.h / 2, z)
      return { lat: nc.lat, lon: nc.lon, z }
    })
  }

  // Wheel needs a non-passive listener to stop the page scrolling.
  const wheelRef = useRef(null)
  useEffect(() => {
    wheelRef.current = (e) => {
      e.preventDefault()
      const r = boxRef.current.getBoundingClientRect()
      zoomAt(e.deltaY < 0 ? 1 : -1, e.clientX - r.left, e.clientY - r.top)
    }
  })
  useEffect(() => {
    const el = boxRef.current
    const h = (e) => wheelRef.current?.(e)
    el.addEventListener('wheel', h, { passive: false })
    return () => el.removeEventListener('wheel', h)
  }, [])

  const onPointerDown = (e) => {
    if (e.button !== 0 || e.target.closest('[data-geo-ui]')) return
    drag.current = { x: e.clientX, y: e.clientY, moved: false, start: { ...view } }
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  const onPointerMove = (e) => {
    const d = drag.current
    if (!d) return
    const dx = e.clientX - d.x, dy = e.clientY - d.y
    if (!d.moved && Math.abs(dx) + Math.abs(dy) > 3) { d.moved = true; setDragging(true) }
    if (!d.moved) return
    const c = project(d.start.lat, d.start.lon, d.start.z)
    const n = unproject(c.x - dx, c.y - dy, d.start.z)
    setView({ lat: Math.max(-MAX_LAT, Math.min(MAX_LAT, n.lat)), lon: ((n.lon + 540) % 360) - 180, z: d.start.z })
  }
  const onPointerUp = (e) => {
    const d = drag.current
    drag.current = null
    setDragging(false)
    if (d && !d.moved && onMapClick && !e.target.closest('[data-geo-point]')) {
      const r = boxRef.current.getBoundingClientRect()
      const ll = unproject(origin.x + e.clientX - r.left, origin.y + e.clientY - r.top, view.z)
      onMapClick({ lat: +ll.lat.toFixed(6), lon: +ll.lon.toFixed(6) })
    }
  }

  // Tiles covering the viewport.
  const tiles = useMemo(() => {
    if (!tileUrl) return []
    const n = 2 ** view.z
    const out = []
    const x0 = Math.floor(origin.x / TILE), x1 = Math.floor((origin.x + size.w) / TILE)
    const y0 = Math.max(0, Math.floor(origin.y / TILE)), y1 = Math.min(n - 1, Math.floor((origin.y + size.h) / TILE))
    for (let tx = x0; tx <= x1; tx++) {
      for (let ty = y0; ty <= y1; ty++) {
        const wx = ((tx % n) + n) % n
        const src = tileUrl.replace('{z}', view.z).replace('{x}', wx).replace('{y}', ty)
          .replace('{s}', 'abc'[(wx + ty) % 3])
        out.push({ key: `${view.z}/${tx}/${ty}`, src, left: tx * TILE - origin.x, top: ty * TILE - origin.y })
      }
    }
    return out
  }, [tileUrl, view.z, origin.x, origin.y, size.w, size.h])

  // Horizontal copies of the world so panning past ±180° stays covered.
  const worldPx = TILE * 2 ** view.z
  const worldCopies = useMemo(() => {
    const out = []
    for (let k = Math.floor(origin.x / worldPx); k * worldPx < origin.x + size.w; k++) out.push(k)
    return out
  }, [origin.x, size.w, worldPx])

  const graticule = useMemo(() => {
    if (tileUrl) return []
    const step = gridStep(view.z)
    const tl = unproject(origin.x, origin.y, view.z), br = unproject(origin.x + size.w, origin.y + size.h, view.z)
    const out = []
    const lon0 = Math.floor(tl.lon / step) * step
    for (let lon = lon0; lon <= br.lon + step && out.length < 400; lon += step) {
      const x = toScreen(0, lon).x
      out.push({ key: `v${lon.toFixed(2)}`, x1: x, y1: 0, x2: x, y2: size.h, label: `${+lon.toFixed(2)}°`, major: Math.abs(lon % (step * 5)) < 1e-9 })
    }
    const lat0 = Math.floor(br.lat / step) * step
    for (let lat = lat0; lat <= tl.lat + step && out.length < 800; lat += step) {
      if (Math.abs(lat) > MAX_LAT) continue
      const y = toScreen(lat, 0).y
      out.push({ key: `h${lat.toFixed(2)}`, x1: 0, y1: y, x2: size.w, y2: y, label: `${+lat.toFixed(2)}°`, major: Math.abs(lat) < 1e-9 })
    }
    return out
  }, [tileUrl, view.z, origin.x, origin.y, size.w, size.h, toScreen])

  // Grid clustering in screen space: markers closer than CELL px merge.
  const clusters = useMemo(() => {
    const CELL = view.z >= 14 ? 0 : 44
    const placed = points.map((p) => ({ ...p, ...toScreen(p.lat, p.lon) }))
    if (!CELL) return placed.map((p) => ({ ...p, members: [p] }))
    const cells = new Map()
    for (const p of placed) {
      const k = `${Math.floor(p.x / CELL)}:${Math.floor(p.y / CELL)}`
      const c = cells.get(k)
      if (c) c.members.push(p)
      else cells.set(k, { members: [p] })
    }
    return [...cells.values()].map(({ members }) => {
      if (members.length === 1) return { ...members[0], members }
      const x = members.reduce((s, m) => s + m.x, 0) / members.length
      const y = members.reduce((s, m) => s + m.y, 0) / members.length
      const worst = members.reduce((w, m) => (RANK[m.status] > RANK[w] ? m.status : w), 'empty')
      return {
        key: `cluster-${members.map((m) => m.key).join(',')}`, x, y, status: worst, cluster: true, members,
        count: members.reduce((s, m) => s + (m.count || 1), 0),
        label: `${members.length} locations`,
      }
    })
  }, [points, toScreen, view.z])

  const visible = (p) => p.x > -60 && p.y > -60 && p.x < size.w + 60 && p.y < size.h + 60

  const clickCluster = (c) => {
    if (!c.cluster) { onPointClick?.(c); return }
    const ll = unproject(origin.x + c.x, origin.y + c.y, view.z)
    setView({ lat: ll.lat, lon: ll.lon, z: Math.min(MAX_Z, view.z + 2) })
  }

  return (
    <div ref={boxRef}
      onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp}
      style={{
        position: 'relative', overflow: 'hidden', width: '100%', height: '100%', touchAction: 'none',
        background: 'var(--geo-water)', userSelect: 'none',
        cursor: picking ? 'crosshair' : dragging ? 'grabbing' : 'grab',
      }}
      role="application" aria-label="Geographic map">
      <svg width={size.w} height={size.h} style={{ position: 'absolute', inset: 0 }} aria-hidden="true">
        {countries && worldCopies.map((k) => (
          <g key={`w${k}`} transform={`translate(${k * worldPx - origin.x},${-origin.y}) scale(${2 ** view.z})`}>
            {countries.map((c) => (
              <path key={c.key ?? c.d.length} d={c.d} fill="var(--geo-land)" stroke="var(--geo-border)"
                strokeWidth={0.8} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
            ))}
          </g>
        ))}
      </svg>
      {tiles.map((t) => (
        <img key={t.key} src={t.src} alt="" draggable={false} referrerPolicy="no-referrer"
          onError={(e) => { e.currentTarget.style.visibility = 'hidden' }}
          style={{ position: 'absolute', left: t.left, top: t.top, width: TILE, height: TILE, pointerEvents: 'none' }} />
      ))}
      <svg width={size.w} height={size.h} style={{ position: 'absolute', inset: 0 }}>
        {graticule.map((g) => (
          <g key={g.key}>
            <line x1={g.x1} y1={g.y1} x2={g.x2} y2={g.y2} stroke="var(--geo-grid)" strokeWidth={g.major ? 1 : 0.5} />
            <text x={g.x1 === 0 ? 4 : g.x1 + 3} y={g.y1 === 0 ? 12 : g.y1 - 3} fontSize="9" fill="var(--text-muted)">{g.label}</text>
          </g>
        ))}
        {lines.map((l) => {
          const a = toScreen(l.a.lat, l.a.lon), b = toScreen(l.b.lat, l.b.lon)
          return (
            <line key={l.key} x1={a.x} y1={a.y} x2={b.x} y2={b.y}
              stroke={l.status === 'down' ? STATUS_COLOR.down : (l.color || '#2563eb')}
              strokeWidth={l.width || 2.2} strokeDasharray={l.dashed ? '7 5' : undefined} opacity={0.85}
              onMouseEnter={() => setHover({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, text: l.label })}
              onMouseLeave={() => setHover(null)} style={{ pointerEvents: l.label ? 'stroke' : 'none' }} />
          )
        })}
        {clusters.filter(visible).map((c) => {
          const r = c.cluster ? 15 : c.kind === 'device' ? 6 : 10
          const sel = c.key === selectedKey
          return (
            <g key={c.key} data-geo-point="1" transform={`translate(${c.x},${c.y})`} style={{ cursor: 'pointer' }}
              onClick={() => clickCluster(c)}
              onMouseEnter={() => setHover({ x: c.x, y: c.y - r - 4, text: c.label })}
              onMouseLeave={() => setHover(null)}>
              <title>{c.label}</title>
              {c.kind === 'device' && !c.cluster ? (
                <rect x={-r} y={-r} width={r * 2} height={r * 2} rx="2" fill={STATUS_COLOR[c.status] || STATUS_COLOR.empty}
                  stroke={sel ? 'var(--accent)' : '#fff'} strokeWidth={sel ? 3 : 1.5} />
              ) : (
                <circle r={r} fill={STATUS_COLOR[c.status] || STATUS_COLOR.empty}
                  stroke={sel ? 'var(--accent)' : '#fff'} strokeWidth={sel ? 3 : 2} opacity={c.cluster ? 0.85 : 1} />
              )}
              {(c.cluster || (c.count ?? 0) > 0) && c.kind !== 'device' && (
                <text textAnchor="middle" dy="3.5" fontSize={c.cluster ? 11 : 9} fontWeight="700" fill="#fff">
                  {c.count > 999 ? '999+' : c.count}
                </text>
              )}
            </g>
          )
        })}
      </svg>
      {hover?.text && (
        <div style={{
          position: 'absolute', left: hover.x, top: hover.y, transform: 'translate(-50%, -100%)', pointerEvents: 'none',
          background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 6, padding: '3px 7px',
          fontSize: 11, whiteSpace: 'pre', boxShadow: 'var(--elev-2)', zIndex: 3,
        }}>{hover.text}</div>
      )}
      <div data-geo-ui="1" style={{ position: 'absolute', right: 10, top: 10, display: 'flex', flexDirection: 'column', gap: 4 }}>
        <button className="ui-icon-btn ui-icon-btn-sm" style={{ background: 'var(--bg-elevated)' }} onClick={() => zoomAt(1)} aria-label="Zoom in"><Plus size={14} /></button>
        <button className="ui-icon-btn ui-icon-btn-sm" style={{ background: 'var(--bg-elevated)' }} onClick={() => zoomAt(-1)} aria-label="Zoom out"><Minus size={14} /></button>
        <button className="ui-icon-btn ui-icon-btn-sm" style={{ background: 'var(--bg-elevated)' }} onClick={fit} aria-label="Fit to markers" title="Fit to markers"><Crosshair size={14} /></button>
      </div>
      <div data-geo-ui="1" style={{
        position: 'absolute', right: 0, bottom: 0, fontSize: 10, padding: '2px 6px',
        background: 'color-mix(in srgb, var(--bg-elevated) 80%, transparent)', color: 'var(--text-muted)',
      }}>
        z{view.z} · {view.lat.toFixed(3)}, {view.lon.toFixed(3)}{attribution ? ` · ${attribution}` : ''}
      </div>
    </div>
  )
}

import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart,
  ResponsiveContainer, Tooltip as RTooltip, XAxis, YAxis,
} from 'recharts'
import GeoMap from '../topology/GeoMap'
import { SeverityBadge } from '../ui'
import { LEVEL_BG, LEVEL_COLOR, SERIES_COLORS, ZONE_LABEL, fmtValue } from './constants'

const muted = { color: 'var(--text-muted)', fontSize: 12 }

function Empty({ text = 'No data for this period.' }) {
  return <div style={{ ...muted, display: 'grid', placeItems: 'center', height: '100%' }}>{text}</div>
}

const fmtTime = (iso) => {
  const d = new Date(iso)
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

export function ZoneBadge({ zone }) {
  const z = zone || 'unknown'
  return (
    <span style={{
      display: 'inline-flex', alignItems: 'center', gap: 5, padding: '2px 8px', borderRadius: 999,
      fontSize: 11, fontWeight: 600, background: LEVEL_BG[z], color: LEVEL_COLOR[z],
    }}>
      <span style={{ width: 7, height: 7, borderRadius: '50%', background: LEVEL_COLOR[z] }} />
      {ZONE_LABEL[z] || z}
    </span>
  )
}

/* ── value: tile / gauge / kpi ───────────────────────────────────────── */

function Tile({ data }) {
  const color = data.level ? LEVEL_COLOR[data.level] : 'var(--text-primary)'
  return (
    <div style={{ display: 'grid', placeItems: 'center', height: '100%', textAlign: 'center' }}>
      <div>
        <div className="ui-num" style={{ fontSize: 34, fontWeight: 700, color, lineHeight: 1.1 }}>
          {fmtValue(data.value, data.unit)}
        </div>
        {data.devices_in_scope !== undefined && (
          <div style={muted}>{data.devices_in_scope} device(s) in scope · {data.period}</div>
        )}
      </div>
    </div>
  )
}

export function Gauge({ value, min = 0, max = 100, unit, level, marks = [] }) {
  const lo = Number.isFinite(min) ? min : 0
  const hi = Number.isFinite(max) && max > lo ? max : (value > lo ? value * 1.25 : lo + 100)
  const frac = value == null ? 0 : Math.max(0, Math.min(1, (value - lo) / (hi - lo)))
  const angle = (f) => Math.PI * (1 - f)
  const pt = (f, r) => [100 + r * Math.cos(angle(f)), 100 - r * Math.sin(angle(f))]
  const arc = (f0, f1, r) => {
    const [x0, y0] = pt(f0, r)
    const [x1, y1] = pt(f1, r)
    return `M ${x0} ${y0} A ${r} ${r} 0 ${f1 - f0 > 0.5 ? 1 : 0} 1 ${x1} ${y1}`
  }
  const color = level ? LEVEL_COLOR[level] : 'var(--accent)'
  return (
    <svg viewBox="0 0 200 120" style={{ width: '100%', height: '100%' }} role="img"
      aria-label={`Gauge ${fmtValue(value, unit)}`}>
      <path d={arc(0, 1, 80)} stroke="var(--bg-hover)" strokeWidth="16" fill="none" />
      {frac > 0 && <path d={arc(0, Math.max(frac, 0.001), 80)} stroke={color} strokeWidth="16" fill="none" />}
      {marks.filter((m) => m.value != null).map((m) => {
        const f = Math.max(0, Math.min(1, (m.value - lo) / (hi - lo)))
        const [x0, y0] = pt(f, 68)
        const [x1, y1] = pt(f, 92)
        return <line key={m.label} x1={x0} y1={y0} x2={x1} y2={y1} stroke={m.color} strokeWidth="2.5" />
      })}
      <text x="100" y="92" textAnchor="middle" fontSize="22" fontWeight="700" fill="var(--text-primary)">
        {fmtValue(value, unit)}
      </text>
      <text x="22" y="116" fontSize="9" fill="var(--text-muted)">{fmtValue(lo)}</text>
      <text x="178" y="116" fontSize="9" textAnchor="end" fill="var(--text-muted)">{fmtValue(hi)}</text>
    </svg>
  )
}

function Kpi({ data }) {
  const k = data.kpi || {}
  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', gap: 6 }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
        <ZoneBadge zone={data.zone} />
        <span style={muted}>{k.period ? `This ${k.period} to date` : ''}</span>
      </div>
      <div style={{ flex: 1, minHeight: 0 }}>
        <Gauge value={data.value} min={data.min} max={data.max} unit={data.unit} level={data.zone}
          marks={[{ label: 'target', value: data.target, color: 'var(--success)' },
            { label: 'amber', value: data.amber, color: 'var(--warning)' }]} />
      </div>
      <div style={{ ...muted, display: 'flex', justifyContent: 'space-between', gap: 8 }}>
        <span>Target {fmtValue(data.target, data.unit)} · amber {fmtValue(data.amber, data.unit)}</span>
        {k.previous && (
          <span>Previous {fmtValue(k.previous.value, data.unit)} <ZoneBadge zone={k.previous.zone} /></span>
        )}
      </div>
    </div>
  )
}

/* ── series: line / area ─────────────────────────────────────────────── */

function SeriesChart({ type, data }) {
  const { rows, keys } = useMemo(() => {
    const byT = new Map()
    const ks = []
    ;(data.series || []).forEach((s, i) => {
      const k = `s${i}`
      ks.push({ k, label: s.label })
      for (const [t, v] of s.points || []) {
        if (!byT.has(t)) byT.set(t, { t })
        byT.get(t)[k] = v
      }
    })
    return { rows: [...byT.values()].sort((a, b) => (a.t < b.t ? -1 : 1)), keys: ks }
  }, [data])
  if (!rows.length) return <Empty />
  const Chart = type === 'area' ? AreaChart : LineChart
  return (
    <ResponsiveContainer width="100%" height="100%">
      <Chart data={rows} margin={{ top: 6, right: 8, bottom: 0, left: -10 }}>
        <CartesianGrid stroke="var(--chart-grid)" vertical={false} />
        <XAxis dataKey="t" tickFormatter={fmtTime} tick={{ fontSize: 10 }} minTickGap={40} />
        <YAxis tick={{ fontSize: 10 }} tickFormatter={(v) => fmtValue(v, data.unit === 'bps' ? 'bps' : undefined)} />
        <RTooltip labelFormatter={fmtTime} formatter={(v) => fmtValue(v, data.unit)} />
        {keys.length > 1 && <Legend wrapperStyle={{ fontSize: 10 }} />}
        {keys.map(({ k, label }, i) => (type === 'area'
          ? <Area key={k} dataKey={k} name={label} stroke={SERIES_COLORS[i % 10]} fill={SERIES_COLORS[i % 10]}
            fillOpacity={0.15} isAnimationActive={false} connectNulls />
          : <Line key={k} dataKey={k} name={label} stroke={SERIES_COLORS[i % 10]} dot={false}
            isAnimationActive={false} connectNulls />))}
      </Chart>
    </ResponsiveContainer>
  )
}

/* ── rows: table / bar / pie / topn / alarms ─────────────────────────── */

function cellText(v, key, unit) {
  if (v === true) return 'Yes'
  if (v === false) return ''
  if (typeof v === 'string' && /^\d{4}-\d{2}-\d{2}T/.test(v)) return fmtTime(v)
  if (typeof v === 'number') return fmtValue(v, key === 'value' ? unit : undefined)
  return v ?? '—'
}

function Table({ data, sortable = true }) {
  const [sort, setSort] = useState(null)
  const [q, setQ] = useState('')
  const cols = useMemo(() => (data.columns?.length ? data.columns
    : [{ key: 'label', label: 'Name' }, { key: 'value', label: 'Value' }]), [data.columns])
  const rows = useMemo(() => {
    let r = data.rows || []
    if (q.trim()) {
      const s = q.trim().toLowerCase()
      r = r.filter((row) => cols.some((c) => String(row[c.key] ?? '').toLowerCase().includes(s)))
    }
    if (sort) {
      r = [...r].sort((a, b) => {
        const x = a[sort.key], y = b[sort.key]
        if (x == null) return 1
        if (y == null) return -1
        const c = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y))
        return sort.dir === 'asc' ? c : -c
      })
    }
    return r
  }, [data, q, sort, cols])
  if (!(data.rows || []).length) return <Empty />
  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', gap: 4 }}>
      {(data.rows || []).length > 8 && (
        <input className="ui-input" style={{ height: 26, fontSize: 12 }} placeholder="Search…"
          value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search this table" />
      )}
      <div style={{ overflow: 'auto', flex: 1, minHeight: 0 }}>
        <table className="w-full" style={{ fontSize: 12, borderCollapse: 'collapse' }}>
          <thead>
            <tr>
              {cols.map((c) => (
                <th key={c.key} style={{ textAlign: 'left', padding: '4px 6px', position: 'sticky', top: 0,
                  background: 'var(--bg-surface)', color: 'var(--text-muted)', fontWeight: 600,
                  cursor: sortable ? 'pointer' : 'default', whiteSpace: 'nowrap' }}
                onClick={() => sortable && setSort((s) => ({
                  key: c.key, dir: s?.key === c.key && s.dir === 'desc' ? 'asc' : 'desc' }))}>
                  {c.label}{sort?.key === c.key ? (sort.dir === 'asc' ? ' ▲' : ' ▼') : ''}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={r.id ?? `${r.label}-${i}`} style={{ borderTop: '1px solid var(--border-subtle)' }}>
                {cols.map((c) => {
                  const styled = c.key === 'value' || c.key === 'zone'
                  const lvl = c.key === 'zone' ? r.zone : r.level
                  return (
                    <td key={c.key} style={{ padding: '4px 6px',
                      color: styled && lvl ? LEVEL_COLOR[lvl] : undefined,
                      background: styled && lvl ? LEVEL_BG[lvl] : undefined,
                      fontWeight: styled && lvl ? 600 : undefined }}>
                      {c.key === 'severity' && r.severity ? <SeverityBadge severity={r.severity} />
                        : c.key === 'zone' ? <ZoneBadge zone={r.zone} />
                          : c.key === 'label' && r.device_id && data.linkDevices
                            ? <Link to={`/inventory/${r.device_id}`}>{r.label}</Link>
                            : cellText(r[c.key], c.key, data.unit)}
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function Bars({ data, horizontal }) {
  const rows = (data.rows || []).filter((r) => typeof r.value === 'number')
  if (!rows.length) return <Empty />
  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={rows} layout={horizontal ? 'vertical' : 'horizontal'}
        margin={{ top: 4, right: 12, bottom: 0, left: horizontal ? 4 : -10 }}>
        <CartesianGrid stroke="var(--chart-grid)" horizontal={!horizontal} vertical={horizontal} />
        {horizontal ? (
          <>
            <XAxis type="number" tick={{ fontSize: 10 }} />
            <YAxis type="category" dataKey="label" width={110} tick={{ fontSize: 10 }} />
          </>
        ) : (
          <>
            <XAxis dataKey="label" tick={{ fontSize: 10 }} interval={0} />
            <YAxis tick={{ fontSize: 10 }} />
          </>
        )}
        <RTooltip formatter={(v) => fmtValue(v, data.unit)} />
        <Bar dataKey="value" isAnimationActive={false}>
          {rows.map((r, i) => (
            <Cell key={i} fill={r.level ? LEVEL_COLOR[r.level] : SERIES_COLORS[horizontal ? 0 : i % 10]} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  )
}

function Pies({ data }) {
  const rows = (data.rows || []).filter((r) => typeof r.value === 'number' && r.value > 0)
  if (!rows.length) return <Empty />
  return (
    <ResponsiveContainer width="100%" height="100%">
      <PieChart>
        <Pie data={rows} dataKey="value" nameKey="label" innerRadius="45%" outerRadius="80%"
          isAnimationActive={false}>
          {rows.map((r, i) => <Cell key={i} fill={r.level ? LEVEL_COLOR[r.level] : SERIES_COLORS[i % 10]} />)}
        </Pie>
        <RTooltip formatter={(v) => fmtValue(v, data.unit)} />
        <Legend wrapperStyle={{ fontSize: 10 }} />
      </PieChart>
    </ResponsiveContainer>
  )
}

function MapWidget({ data }) {
  const points = useMemo(() => {
    const out = []
    for (const s of data.sites || []) {
      if (s.latitude == null) continue
      out.push({ key: `s${s.id}`, kind: 'site', lat: s.latitude, lon: s.longitude, status: s.status,
        count: s.device_count, label: `${s.name}\n${s.up ?? 0} up · ${s.down ?? 0} down`, data: s })
    }
    for (const d of data.devices || []) {
      if (!d.own_coordinates || d.latitude == null) continue
      out.push({ key: `d${d.id}`, kind: 'device', lat: d.latitude, lon: d.longitude, status: d.status,
        label: `${d.label}\n${d.ip_address} · ${d.status}`, data: d })
    }
    return out
  }, [data])
  const lines = useMemo(() => {
    const byId = Object.fromEntries((data.sites || []).map((s) => [s.id, s]))
    return (data.site_links || []).map((l) => {
      const a = byId[l.site_a_id], b = byId[l.site_b_id]
      if (!a || !b || a.latitude == null || b.latitude == null) return null
      return { key: `${l.site_a_id}-${l.site_b_id}`, a: { lat: a.latitude, lon: a.longitude },
        b: { lat: b.latitude, lon: b.longitude }, status: l.status, dashed: !l.manual, width: 2,
        color: '#6366f1', label: `${a.name} ↔ ${b.name}` }
    }).filter(Boolean)
  }, [data])
  if (!points.length) return <Empty text="No sites or devices with coordinates in scope." />
  const tileUrl = data.tiles?.mode && data.tiles.mode !== 'none' ? data.tiles.url : null
  return (
    <div style={{ position: 'relative', height: '100%', borderRadius: 6, overflow: 'hidden' }}>
      <GeoMap tileUrl={tileUrl} attribution={data.tiles?.attribution} points={points} lines={lines} />
    </div>
  )
}

/** Render one widget's data. `type` is the widget type, `data` the API payload. */
export default function WidgetView({ type, data }) {
  if (!data) return <Empty text="Loading…" />
  if (data.kind === 'error') {
    return <div style={{ ...muted, color: 'var(--danger)', padding: 6 }}>{data.error}</div>
  }
  if (data.kind === 'map') return <MapWidget data={data} />
  if (data.kind === 'series') return <SeriesChart type={type === 'area' ? 'area' : 'line'} data={data} />
  if (data.kind === 'value') {
    if (type === 'kpi') return <Kpi data={data} />
    if (type === 'gauge') {
      return <Gauge value={data.value} min={data.min} max={data.max} unit={data.unit} level={data.level} />
    }
    return <Tile data={data} />
  }
  if (data.kind === 'rows') {
    if (type === 'bar') return <Bars data={data} />
    if (type === 'topn') return <Bars data={data} horizontal />
    if (type === 'pie') return <Pies data={data} />
    return <Table data={{ ...data, linkDevices: true }} />
  }
  return <Empty />
}

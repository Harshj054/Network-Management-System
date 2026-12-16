import { memo } from 'react'
/**
 * Presentational pieces for the operations dashboard.
 *
 * Kept out of the page so the page reads as a layout rather than a wall of
 * SVG. Each takes data already shaped by /api/dashboard/summary — none of
 * them fetch, aggregate or sort, so what the server measured is what gets
 * drawn.
 *
 * Colour is never the only channel. Every series that is coloured also
 * carries its value as text, and the donut is paired with a legend that
 * lists each slice and its count: a donut read by hue alone fails for
 * red/green-blind viewers, who are a meaningful slice of any ops team.
 */

import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Line, ResponsiveContainer,
  Tooltip as RTooltip, XAxis, YAxis,
} from 'recharts'
import { SEVERITY_META } from '../ui/severity'

/* Axis and grid styling, shared so every chart on the page reads as one
   family. Grid lines sit under the data deliberately — they orient, they do
   not compete. */
const AXIS = {
  stroke: 'var(--text-muted)',
  fontSize: 10,
  tickLine: false,
  axisLine: false,
}
const GRID = { stroke: 'var(--border-subtle)', strokeDasharray: '2 4', vertical: false }

const TOOLTIP_STYLE = {
  contentStyle: {
    background: 'var(--bg-elevated)',
    border: '1px solid var(--border)',
    borderRadius: 8,
    fontSize: 11.5,
    boxShadow: 'var(--elev-3)',
  },
  labelStyle: { color: 'var(--text-muted)', fontSize: 10, marginBottom: 2 },
  itemStyle: { padding: 0 },
}

const clockLabel = (iso) =>
  new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

const dayLabel = (iso) =>
  new Date(iso).toLocaleDateString([], { month: 'short', day: 'numeric' })

/* Hourly buckets spanning days: the date alone repeats for every hour of
   the same day, which reads as a broken axis. */
const dayHourLabel = (iso) => {
  const d = new Date(iso)
  return `${d.toLocaleDateString([], { day: 'numeric', month: 'short' })} ${String(d.getHours()).padStart(2, '0')}h`
}

/* ── Stat tile ──────────────────────────────────────────────────────────
   The headline number, with an optional sparkline behind it. The spark is
   decoration for the number, not a chart in its own right: no axes, no
   tooltip, and it is skipped entirely below three points, where a two-point
   line implies a trend that has not been measured. */
function _StatTile({
  label, value, sub, icon: Icon, tone, spark, sparkKey = 'v', onClick,
}) {
  const colour = tone || 'var(--text-primary)'
  const Tag = onClick ? 'button' : 'div'
  return (
    <Tag
      type={onClick ? 'button' : undefined}
      onClick={onClick}
      className="dash-tile"
      style={onClick ? { cursor: 'pointer' } : undefined}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="ui-eyebrow truncate">{label}</span>
        {Icon && <Icon size={14} style={{ color: 'var(--text-muted)' }} aria-hidden="true" />}
      </div>
      <p className="ui-num font-semibold leading-none mt-2" style={{ fontSize: 26, color: colour }}>
        {value}
      </p>
      {sub && <p className="ui-meta mt-1.5 truncate">{sub}</p>}
      {spark && spark.length >= 3 && (
        <div className="dash-tile-spark" aria-hidden="true">
          <ResponsiveContainer width="100%" height={28}>
            <AreaChart data={spark} margin={{ top: 2, right: 0, bottom: 0, left: 0 }}>
              <defs>
                <linearGradient id={`sp-${sparkKey}-${label.replace(/\W/g, '')}`} x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={colour} stopOpacity={0.32} />
                  <stop offset="100%" stopColor={colour} stopOpacity={0} />
                </linearGradient>
              </defs>
              <Area
                type="monotone" dataKey={sparkKey} stroke={colour} strokeWidth={1.4}
                fill={`url(#sp-${sparkKey}-${label.replace(/\W/g, '')})`} isAnimationActive={false} dot={false}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      )}
    </Tag>
  )
}

/* ── Utilisation + coverage over time ──────────────────────────────────
   Two different units on one chart, so they get two axes: percentages left,
   a device count right. Reporting coverage is a line rather than an area
   because it is a headcount, not a quantity that fills. */
function _TrendChart({ data, hours, monitoredTotal }) {
  const label = hours <= 6 ? clockLabel : hours > 48 ? dayLabel : clockLabel
  return (
    <ResponsiveContainer width="100%" height="100%">
      <AreaChart data={data} margin={{ top: 6, right: 2, bottom: 0, left: 0 }}>
        <defs>
          <linearGradient id="gCpu" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--accent)" stopOpacity={0.34} />
            <stop offset="100%" stopColor="var(--accent)" stopOpacity={0.02} />
          </linearGradient>
          <linearGradient id="gMem" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="#8B5CF6" stopOpacity={0.3} />
            <stop offset="100%" stopColor="#8B5CF6" stopOpacity={0.02} />
          </linearGradient>
        </defs>
        <CartesianGrid {...GRID} />
        <XAxis dataKey="bucket" {...AXIS} tickFormatter={label} minTickGap={42} />
        {/* Two units on one chart, so two axes. Widths are explicit because
            the default clips a three-digit tick plus its unit. */}
        <YAxis {...AXIS} domain={[0, 100]} width={40} tickFormatter={(v) => `${v}%`} />
        <YAxis
          {...AXIS} yAxisId="count" orientation="right" width={32}
          domain={[0, Math.max(monitoredTotal, 1)]} allowDecimals={false}
        />
        <RTooltip
          {...TOOLTIP_STYLE}
          labelFormatter={(v) => new Date(v).toLocaleString()}
          formatter={(v, n) => [n === 'Reporting' ? `${v} devices` : `${v}%`, n]}
        />
        <Area
          type="monotone" dataKey="cpu" name="CPU" stroke="var(--accent)"
          strokeWidth={1.6} fill="url(#gCpu)" isAnimationActive={false} dot={false} connectNulls
        />
        <Area
          type="monotone" dataKey="memory" name="Memory" stroke="#8B5CF6"
          strokeWidth={1.6} fill="url(#gMem)" isAnimationActive={false} dot={false} connectNulls
        />
        <Line
          yAxisId="count" type="stepAfter" dataKey="reporting" name="Reporting"
          stroke="var(--success)" strokeWidth={1.4} strokeDasharray="3 3"
          isAnimationActive={false} dot={false} connectNulls
        />
      </AreaChart>
    </ResponsiveContainer>
  )
}

/* ── Top-N horizontal bars ─────────────────────────────────────────────
   A ranked list, so the bars are horizontal: names read left-to-right at
   any length, where a vertical bar chart would rotate them. The value is
   printed on every row, so the bar is reinforcement rather than the only
   way to read the number. */
function _BarList({ rows, max = 100, unit = '%', onPick, emptyLabel = 'No data in range' }) {
  if (!rows?.length) {
    return <p className="ui-meta mt-3">{emptyLabel}</p>
  }
  return (
    <ul className="mt-3 space-y-2 list-none p-0 m-0">
      {rows.map((r) => {
        const pct = Math.min(100, Math.max(0, (Number(r.value) / max) * 100))
        const tone = pct >= 90 ? 'var(--danger)' : pct >= 75 ? 'var(--warning)' : 'var(--accent)'
        return (
          <li key={r.key}>
            <button
              type="button"
              onClick={onPick ? () => onPick(r) : undefined}
              className="dash-barrow"
              style={onPick ? { cursor: 'pointer' } : { cursor: 'default' }}
            >
              <span className="dash-barrow-name" title={r.label}>{r.label}</span>
              <span className="dash-barrow-track">
                <span className="dash-barrow-fill" style={{ width: `${pct}%`, background: tone }} />
              </span>
              <span className="ui-num dash-barrow-value" style={{ color: tone }}>
                {typeof r.value === 'number' ? r.value.toFixed(unit === '%' ? 0 : 1) : r.value}{unit}
              </span>
            </button>
            {r.caption && <span className="dash-barrow-caption" title={r.caption}>{r.caption}</span>}
          </li>
        )
      })}
    </ul>
  )
}

/* ── Composition donut ─────────────────────────────────────────────────
   Hand-rolled rather than a Recharts PieChart: at this size the only thing
   needed is arc lengths, and the legend beside it carries the names and
   counts that make it readable without colour. */
const SLICE_COLOURS = [
  'var(--accent)', '#8B5CF6', '#2BE07E', '#38BDF8', '#F59E0B', '#FF5247', '#94A3B8',
]

function _Donut({ data, size = 132, thickness = 13, centreValue, centreLabel }) {
  const total = data.reduce((sum, d) => sum + (d.value || 0), 0)
  const r = (size - thickness) / 2
  const circ = 2 * Math.PI * r
  let offset = 0

  return (
    <div className="flex items-center gap-5">
      <div className="relative shrink-0" style={{ width: size, height: size }}>
        <svg width={size} height={size} style={{ transform: 'rotate(-90deg)' }} aria-hidden="true">
          <circle
            cx={size / 2} cy={size / 2} r={r} fill="none"
            stroke="var(--bg-hover)" strokeWidth={thickness}
          />
          {total > 0 && data.map((d, i) => {
            const dash = (d.value / total) * circ
            const el = (
              <circle
                key={d.name} cx={size / 2} cy={size / 2} r={r} fill="none"
                stroke={SLICE_COLOURS[i % SLICE_COLOURS.length]} strokeWidth={thickness}
                strokeDasharray={`${dash} ${circ - dash}`} strokeDashoffset={-offset}
              />
            )
            offset += dash
            return el
          })}
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center">
          <span className="ui-num font-semibold" style={{ fontSize: 21, color: 'var(--text-primary)' }}>
            {centreValue ?? total}
          </span>
          <span className="ui-eyebrow">{centreLabel}</span>
        </div>
      </div>
      <ul className="flex-1 min-w-0 space-y-1.5 list-none p-0 m-0">
        {data.map((d, i) => (
          <li key={d.name} className="flex items-center gap-2.5">
            <span
              className="shrink-0"
              style={{
                width: 9, height: 9, borderRadius: 2,
                background: SLICE_COLOURS[i % SLICE_COLOURS.length],
              }}
            />
            <span className="text-[12px] flex-1 truncate capitalize" style={{ color: 'var(--text-secondary)' }}>
              {String(d.name).replace(/_/g, ' ')}
            </span>
            <span className="ui-num text-[12px] font-semibold" style={{ color: 'var(--text-primary)' }}>
              {d.value}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/* ── Alert volume ──────────────────────────────────────────────────────
   Stacked bars by severity over the last week. Counts per bucket, so bars
   rather than an area: an area implies a continuous quantity between
   samples, and an alert either fired in that hour or it did not. */
function _AlertVolume({ data }) {
  return (
    <ResponsiveContainer width="100%" height="100%">
      <BarChart data={data} margin={{ top: 4, right: 2, bottom: 0, left: 0 }}>
        <CartesianGrid {...GRID} />
        <XAxis dataKey="bucket" {...AXIS} tickFormatter={dayHourLabel} minTickGap={56} />
        <YAxis {...AXIS} width={34} allowDecimals={false} />
        <RTooltip
          {...TOOLTIP_STYLE}
          labelFormatter={(v) => new Date(v).toLocaleString()}
          cursor={{ fill: 'var(--bg-hover)' }}
        />
        <Bar dataKey="warning" name="Warning" stackId="s" fill={SEVERITY_META.warning.bar} isAnimationActive={false} />
        <Bar dataKey="minor" name="Minor" stackId="s" fill={SEVERITY_META.minor.bar} isAnimationActive={false} />
        <Bar dataKey="major" name="Major" stackId="s" fill={SEVERITY_META.major.bar} isAnimationActive={false} />
        <Bar dataKey="critical" name="Critical" stackId="s" fill={SEVERITY_META.critical.bar} isAnimationActive={false} radius={[2, 2, 0, 0]} />
      </BarChart>
    </ResponsiveContainer>
  )
}

// Charts are pure over their props; re-rendering them on an unrelated
// parent state change rebuilds every SVG path for no reason.
export const StatTile = memo(_StatTile)
export const TrendChart = memo(_TrendChart)
export const BarList = memo(_BarList)
export const Donut = memo(_Donut)
export const AlertVolume = memo(_AlertVolume)

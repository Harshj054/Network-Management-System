import { useState, useEffect, useMemo } from 'react'
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer,
} from 'recharts'
import { ArrowDown, ArrowUp, Gauge, Activity } from 'lucide-react'
import api from '../../api'
import { Card, CardHeader, EmptyState, TableSkeleton } from '../ui'
import { fmtBits } from '../../utils/format'
import { TIER_LABEL, fmtBucket, fmtTick } from '../../utils/timeRange'

/* Interface throughput.
 *
 * Two series on one axis, both in bits per second. Deliberately not a
 * dual-axis chart and deliberately not mirrored: the reader's job here is to
 * compare inbound against outbound, which a shared scale answers directly
 * and a split one makes impossible.
 *
 * Colour comes from --series-rx / --series-tx, which were picked against
 * each theme's card surface with a palette validator rather than by eye.
 * Direction is additionally carried by the arrow glyphs in the legend and
 * the tiles, so the pair never depends on hue alone.
 */

const ALL = '__all__'

const RX = 'var(--series-rx)'
const TX = 'var(--series-tx)'

/* A y-axis in bits needs its own tick formatter: Recharts' default prints
   183833503 in full and the axis gutter then eats a third of the plot. */
function axisTick(v) {
  if (v >= 1e9) return `${(v / 1e9).toFixed(1)}G`
  if (v >= 1e6) return `${Math.round(v / 1e6)}M`
  if (v >= 1e3) return `${Math.round(v / 1e3)}k`
  return String(v)
}

const SERIES_NAME = {
  in_bps: 'Inbound', out_bps: 'Outbound', in_max_bps: 'Inbound peak', out_max_bps: 'Outbound peak',
}

function BandwidthTooltip({ active, payload, tier }) {
  if (!active || !payload?.length) return null
  const row = payload[0].payload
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
      <p className="ui-eyebrow mb-1.5">{row.t ? fmtBucket(row.t, tier) : row.time}</p>
      {/* The swatch carries the series identity; the text stays in the
          normal ink. Colouring the label itself drops it to the contrast of
          the series colour, which is chosen for marks, not for reading. */}
      {payload.map((p) => (
        <p key={p.dataKey} className="flex items-center gap-2 m-0 mt-1">
          <span
            className="inline-block rounded-full shrink-0"
            style={{ width: 7, height: 7, background: p.stroke }}
            aria-hidden="true"
          />
          <span>{SERIES_NAME[p.dataKey] || p.name}</span>
          <strong className="ui-num ml-auto">{fmtBits(p.value)}</strong>
        </p>
      ))}
    </div>
  )
}

function Tile({ label, value, sub, icon: Icon, color }) {
  return (
    <div className="ui-bw-tile">
      <span className="ui-eyebrow flex items-center gap-1.5">
        {Icon && <Icon size={12} style={{ color }} aria-hidden="true" />}
        {label}
      </span>
      <p className="ui-bw-tile-value" style={{ color: color || 'var(--text-primary)' }}>
        {value}
      </p>
      {sub && <p className="ui-meta m-0">{sub}</p>}
    </div>
  )
}

export default function BandwidthPanel({ deviceId, range, initialIface = '' }) {
  /* '' means "no choice made" and lets the server pick the busiest
     interface; ALL is the explicit summed view. Mounted with a key of
     deviceId by the parent, so moving between devices resets this without
     an effect that writes state during render. */
  const [iface, setIface] = useState(initialIface)

  /* One piece of state for the whole request, stamped with the parameters
     that produced it. Loading is then derived by comparing that stamp to
     what is currently being asked for, rather than being a second flag set
     synchronously inside the effect -- which React flags as a cascading
     render, and which goes out of sync the moment a response is dropped. */
  const reqKey = `${deviceId}|${range.key}|${iface}`
  const [result, setResult] = useState({ key: null, data: null })

  useEffect(() => {
    let cancelled = false
    api.get(`/metrics/bandwidth/${deviceId}`, {
      params: {
        ...(range.preset ? { preset: range.preset } : { hours: range.hours }),
        ...(iface ? { interface: iface } : {}),
      },
    })
      .then((r) => { if (!cancelled) setResult({ key: reqKey, data: r.data }) })
      .catch(() => { if (!cancelled) setResult({ key: reqKey, data: null }) })
    return () => { cancelled = true }
  }, [deviceId, range.preset, range.hours, iface, reqKey])

  const loading = result.key !== reqKey
  const data = result.data
  const interfaces = data?.interfaces ?? []
  /* Which interface the server actually charted. With nothing selected
     that is the busiest one, and the select has to show it as current. */
  const active = data?.summary?.interface ?? null

  const chartData = useMemo(() => (data?.series ?? []).map((p) => ({
    ...p,
    t: p.time,
    time: fmtTick(p.time, range.key),
  })), [data, range.key])
  const tier = data?.summary?.tier || 'raw'
  // Summaries of one interface carry each bucket's true peak.
  const hasPeaks = chartData.some((p) => p.in_max_bps != null)

  const latest = chartData[chartData.length - 1]
  const summary = data?.summary
  const selected = interfaces.find((i) => i.name === active)
  const speed = selected?.speed_bps

  const util = speed && summary
    ? Math.max(summary.peak_in_bps, summary.peak_out_bps) / speed * 100
    : null

  return (
    <Card className="p-5 mb-5">
      <CardHeader
        title="Bandwidth"
        action={
          interfaces.length > 0 ? (
            <label className="flex items-center gap-2">
              <span className="ui-meta">Interface</span>
              <select
                className="ui-select"
                value={iface || active || ''}
                onChange={(e) => setIface(e.target.value)}
              >
                {interfaces.map((i) => (
                  <option key={i.name} value={i.name}>
                    {i.name} · {fmtBits(i.in_bps + i.out_bps)}
                  </option>
                ))}
                <option value={ALL}>All interfaces (sum)</option>
              </select>
            </label>
          ) : null
        }
      />

      {loading && !data ? (
        <div className="mt-4"><TableSkeleton rows={4} columns={4} /></div>
      ) : chartData.length === 0 ? (
        <EmptyState
          icon={Activity}
          title="No throughput in this window"
          description={
            interfaces.length === 0
              ? 'Interface counters are collected over SNMP. Two consecutive polls are needed before a rate can be worked out.'
              : 'This interface reported counters but they did not change — no traffic passed in the selected range.'
          }
          className="!py-10"
        />
      ) : (
        <>
          <div className="ui-bw-tiles mt-4">
            <Tile
              label="Inbound avg" icon={ArrowDown} color={RX}
              value={fmtBits(summary?.avg_in_bps)}
              sub={`latest ${fmtBits(latest?.in_bps)} · min ${fmtBits(summary?.min_in_bps)}`}
            />
            <Tile
              label="Outbound avg" icon={ArrowUp} color={TX}
              value={fmtBits(summary?.avg_out_bps)}
              sub={`latest ${fmtBits(latest?.out_bps)} · min ${fmtBits(summary?.min_out_bps)}`}
            />
            <Tile
              label="Peak inbound" value={fmtBits(summary?.peak_in_bps)}
              sub={`over ${range.label === '1H' || range.label === '6H' ? range.label : `the ${range.label.toLowerCase()}`}`}
            />
            <Tile
              label="Peak outbound" value={fmtBits(summary?.peak_out_bps)}
              sub={`over ${range.label === '1H' || range.label === '6H' ? range.label : `the ${range.label.toLowerCase()}`}`}
            />
            <Tile
              label="Link speed" icon={Gauge}
              value={speed ? fmtBits(speed) : '—'}
              sub={util != null
                ? `peak used ${util < 0.1 ? '<0.1' : util.toFixed(1)}%`
                : 'not reported by the device'}
            />
          </div>

          {/* A legend is present whenever two series share a plot, and the
              arrows repeat the distinction without relying on colour. */}
          <div className="ui-bw-legend">
            <span><i style={{ background: RX }} aria-hidden="true" /><ArrowDown size={11} aria-hidden="true" /> Inbound</span>
            <span><i style={{ background: TX }} aria-hidden="true" /><ArrowUp size={11} aria-hidden="true" /> Outbound</span>
            {hasPeaks && <span className="ui-meta">- - - highest reading in each bucket</span>}
            <span className="ui-meta ml-auto">
              bits/s · {active ? `${active} · ` : 'all interfaces summed · '}
              {summary?.points} {tier === 'raw' ? 'samples' : `${TIER_LABEL[tier]} buckets`}
            </span>
          </div>

          <ResponsiveContainer width="100%" height={236}>
            <AreaChart data={chartData} margin={{ top: 4, right: 8, left: -6, bottom: 0 }}>
              <defs>
                <linearGradient id="bw-rx" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={RX} stopOpacity={0.20} />
                  <stop offset="100%" stopColor={RX} stopOpacity={0.02} />
                </linearGradient>
                <linearGradient id="bw-tx" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={TX} stopOpacity={0.20} />
                  <stop offset="100%" stopColor={TX} stopOpacity={0.02} />
                </linearGradient>
              </defs>
              <CartesianGrid stroke="var(--chart-grid)" vertical={false} />
              <XAxis
                dataKey="time" tickLine={false} axisLine={false}
                tick={{ fontSize: 10, fill: 'var(--text-muted)' }} minTickGap={28}
              />
              {/* No rotated axis label: at this height it overlaps the
                  tick text. The unit is stated once in the legend row
                  instead, where it has room to be read. */}
              <YAxis
                tickLine={false} axisLine={false} width={44}
                tick={{ fontSize: 10, fill: 'var(--text-muted)' }}
                tickFormatter={axisTick}
              />
              <Tooltip content={<BandwidthTooltip tier={tier} />} cursor={{ stroke: 'var(--border)' }} />
              <Area
                type="monotone" dataKey="in_bps" name="Inbound"
                stroke={RX} strokeWidth={2} fill="url(#bw-rx)"
              />
              <Area
                type="monotone" dataKey="out_bps" name="Outbound"
                stroke={TX} strokeWidth={2} fill="url(#bw-tx)"
              />
              {/* Each bucket's highest reading: an hourly average can hide
                  a five-minute burst that filled the link. */}
              {hasPeaks && (
                <Area type="monotone" dataKey="in_max_bps" name="Inbound peak"
                      stroke={RX} strokeWidth={1} strokeDasharray="3 3" fill="none" />
              )}
              {hasPeaks && (
                <Area type="monotone" dataKey="out_max_bps" name="Outbound peak"
                      stroke={TX} strokeWidth={1} strokeDasharray="3 3" fill="none" />
              )}
            </AreaChart>
          </ResponsiveContainer>

          {/* The table is the accessible view of the same numbers, and the
              only place the full per-interface breakdown is readable. */}
          {interfaces.length > 1 && (
            <div className="ui-bw-breakdown">
              <table className="ui-table">
                <thead>
                  <tr>
                    <th>Interface</th>
                    <th className="num">Avg in</th>
                    <th className="num">Avg out</th>
                    <th className="num">Peak in</th>
                    <th className="num">Peak out</th>
                    <th className="num">Link speed</th>
                  </tr>
                </thead>
                <tbody>
                  {interfaces.slice(0, 10).map((i) => (
                    <tr
                      key={i.name}
                      onClick={() => setIface(i.name)}
                      style={{ cursor: 'pointer' }}
                      aria-selected={i.name === active}
                      className={i.name === active ? 'is-active' : undefined}
                    >
                      <td className="ui-cell-mono">{i.name}</td>
                      <td className="num ui-num">{fmtBits(i.in_bps)}</td>
                      <td className="num ui-num">{fmtBits(i.out_bps)}</td>
                      <td className="num ui-num">{fmtBits(i.peak_in_bps)}</td>
                      <td className="num ui-num">{fmtBits(i.peak_out_bps)}</td>
                      <td className="num ui-num" style={{ color: i.speed_bps ? undefined : 'var(--text-muted)' }}>
                        {i.speed_bps ? fmtBits(i.speed_bps) : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </Card>
  )
}

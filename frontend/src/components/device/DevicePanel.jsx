import { useCallback, useEffect, useState } from 'react'
import { Fan, Plug, RefreshCw } from 'lucide-react'
import api from '../../api'
import { Button, Card, CardHeader, Callout, EmptyState, PanelSkeleton, StatusBadge, friendlyError } from '../ui'
import { fmtBits, fmtRelative } from '../../utils/format'

/**
 * Device panel (Task 7.3): a faceplate drawn from the model-matched template
 * (or a generic grid), live port state with tooltips, and fan / power-supply
 * indicators. Refreshes every 30 seconds while open.
 */

const REFRESH_MS = 30_000

const PORT_COLORS = {
  up: '#16a34a', down: '#dc2626', dormant: '#ca8a04', testing: '#ca8a04',
  absent: '#94a3b8', unknown: '#64748b', empty: 'transparent',
}
const SENSOR_COLORS = {
  ok: '#16a34a', warning: '#ca8a04', critical: '#dc2626', absent: '#94a3b8', unknown: '#64748b',
}
const SENSOR_TONE = { ok: 'success', warning: 'warning', critical: 'danger', absent: 'neutral', unknown: 'neutral' }

function speedLabel(bps) {
  if (!bps) return null
  if (bps >= 1e9) return `${bps / 1e9 >= 10 ? Math.round(bps / 1e9) : (bps / 1e9).toFixed(1)} Gbps`
  return `${Math.round(bps / 1e6)} Mbps`
}

function tooltip(p, groupLabel) {
  if (p.status === 'empty') return `${p.label || `${groupLabel} ${p.num}`}: no interface reported`
  const lines = [
    `${p.interface} — ${p.status}`,
    speedLabel(p.speed_bps) && `Speed ${speedLabel(p.speed_bps)}`,
    p.in_bps != null && `In ${fmtBits(p.in_bps)}`,
    p.out_bps != null && `Out ${fmtBits(p.out_bps)}`,
    (p.errors_in || p.errors_out) ? `Errors in ${p.errors_in ?? 0}, out ${p.errors_out ?? 0}` : null,
  ]
  return lines.filter(Boolean).join('\n')
}

function Port({ port, kind, groupLabel, onHover }) {
  const sfp = kind === 'sfp' || kind === 'sfpp' || kind === 'qsfp'
  const color = PORT_COLORS[port.status] || PORT_COLORS.unknown
  const empty = port.status === 'empty'
  return (
    <div
      role="img"
      tabIndex={0}
      aria-label={tooltip(port, groupLabel)}
      title={tooltip(port, groupLabel)}
      onMouseEnter={(e) => onHover({ port, groupLabel, rect: e.currentTarget.getBoundingClientRect() })}
      onMouseLeave={() => onHover(null)}
      onFocus={(e) => onHover({ port, groupLabel, rect: e.currentTarget.getBoundingClientRect() })}
      onBlur={() => onHover(null)}
      style={{
        width: sfp ? 30 : 24, height: sfp ? 18 : 22, borderRadius: sfp ? 2 : '3px 3px 6px 6px',
        background: empty ? 'transparent' : '#1e293b',
        border: `2px solid ${empty ? 'var(--border)' : color}`,
        position: 'relative', display: 'flex', alignItems: 'flex-end', justifyContent: 'center',
        cursor: 'default', outline: 'none',
      }}
    >
      {!empty && (
        <span style={{ position: 'absolute', top: 2, left: 3, width: 5, height: 5, borderRadius: 1, background: color }} />
      )}
      <span style={{ fontSize: 8, color: empty ? 'var(--text-muted)' : '#cbd5e1', lineHeight: 1, marginBottom: 1 }}>
        {port.label ? port.label.replace(/^internal/, 'i') : port.num}
      </span>
    </div>
  )
}

/** Odd numbers on the top row and even below when a group has two rows. */
function rowsOf(group) {
  if (group.rows !== 2) return [group.ports]
  return [group.ports.filter((_, i) => i % 2 === 0), group.ports.filter((_, i) => i % 2 === 1)]
}

function Sensor({ s, Icon }) {
  return (
    <div className="flex items-center gap-2 text-[12.5px]" title={`${s.name}: ${s.status}${s.source ? ` (${s.source})` : ''}`}>
      <Icon size={15} style={{ color: SENSOR_COLORS[s.status] || SENSOR_COLORS.unknown }} aria-hidden="true" />
      <span className="truncate" style={{ maxWidth: 220 }}>{s.name}</span>
      <StatusBadge tone={SENSOR_TONE[s.status] || 'neutral'} label={s.status} dot={false} />
      {s.value != null && <span className="ui-meta">{s.value}</span>}
    </div>
  )
}

export default function DevicePanel({ deviceId }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const [hover, setHover] = useState(null)

  const fetchPanel = useCallback(async (refresh = false) => {
    setBusy(true)
    try {
      const res = await api.get(`/devices/${deviceId}/panel`, { params: refresh ? { refresh: true } : {} })
      setData(res.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Could not load the device panel'))
    } finally {
      setBusy(false)
    }
  }, [deviceId])

  useEffect(() => {
    // fetchPanel sets state only after awaiting the request.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    fetchPanel()
    const t = setInterval(() => fetchPanel(), REFRESH_MS)
    return () => clearInterval(t)
  }, [fetchPanel])

  if (!data && error) return <Callout tone="danger">{error}</Callout>
  if (!data) return <PanelSkeleton />

  const hasPorts = data.groups.some((g) => g.ports.length)
  const fans = data.fans || []
  const psus = data.psus || []

  return (
    <div className="flex flex-col gap-4">
      <Card className="p-5">
        <CardHeader
          title={data.template.matched ? data.template.label : 'Generic port grid'}
          action={(
            <div className="flex items-center gap-2">
              <span className="ui-meta">
                {data.polled_at ? `Ports polled ${fmtRelative(data.polled_at)}` : 'No interface data in the last hour'}
              </span>
              <Button size="sm" variant="secondary" icon={RefreshCw} loading={busy} onClick={() => fetchPanel(true)}>
                Refresh
              </Button>
            </div>
          )}
        />
        {!data.template.matched && (
          <p className="ui-help mt-1 mb-0">
            No faceplate template matches {data.device.vendor || 'this vendor'} {data.device.model || ''};
            physical-looking interfaces are drawn in order instead.
          </p>
        )}
        <div className="flex items-center gap-4 mt-3 text-[12.5px]">
          <span><b style={{ color: PORT_COLORS.up }}>{data.summary.up}</b> up</span>
          <span><b style={{ color: PORT_COLORS.down }}>{data.summary.down}</b> down</span>
          <span><b>{data.summary.other}</b> other</span>
          {error && <span className="ui-meta" style={{ color: 'var(--danger, #dc2626)' }}>{error}</span>}
        </div>

        {hasPorts ? (
          <div
            className="mt-4 p-4 overflow-x-auto"
            style={{ background: '#0f172a', borderRadius: 8, border: '1px solid #334155' }}
          >
            <div className="flex items-start gap-6" style={{ minWidth: 'max-content' }}>
              {data.groups.filter((g) => g.ports.length).map((g) => (
                <div key={g.label}>
                  <div style={{ fontSize: 10, color: '#94a3b8', marginBottom: 4, textTransform: 'uppercase', letterSpacing: '.05em' }}>
                    {g.label}
                  </div>
                  <div className="flex flex-col gap-1.5">
                    {rowsOf(g).map((row, ri) => (
                      <div key={ri} className="flex gap-1.5">
                        {row.map((p) => (
                          <Port key={`${p.num}-${p.label || ''}`} port={p} kind={g.kind} groupLabel={g.label} onHover={setHover} />
                        ))}
                      </div>
                    ))}
                  </div>
                </div>
              ))}
              {(fans.length > 0 || psus.length > 0) && (
                <div className="flex flex-col gap-1.5" aria-label="Fans and power supplies">
                  <div style={{ fontSize: 10, color: '#94a3b8', textTransform: 'uppercase', letterSpacing: '.05em' }}>Hardware</div>
                  <div className="flex gap-1.5">
                    {fans.map((s, i) => (
                      <Fan key={`f${i}`} size={18} style={{ color: SENSOR_COLORS[s.status] || SENSOR_COLORS.unknown }}
                        aria-label={`${s.name}: ${s.status}`}><title>{`${s.name}: ${s.status}`}</title></Fan>
                    ))}
                  </div>
                  <div className="flex gap-1.5">
                    {psus.map((s, i) => (
                      <Plug key={`p${i}`} size={18} style={{ color: SENSOR_COLORS[s.status] || SENSOR_COLORS.unknown }}
                        aria-label={`${s.name}: ${s.status}`}><title>{`${s.name}: ${s.status}`}</title></Plug>
                    ))}
                  </div>
                </div>
              )}
            </div>
          </div>
        ) : (
          <EmptyState title="No ports to draw" description="The poller has not reported interfaces for this device in the last hour." />
        )}

        {hover && (
          <div
            role="tooltip"
            style={{
              position: 'fixed', left: hover.rect.left + hover.rect.width / 2, top: hover.rect.bottom + 8,
              transform: 'translateX(-50%)', zIndex: 60, whiteSpace: 'pre', fontSize: 12,
              background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 6,
              padding: '6px 8px', boxShadow: 'var(--elev-2)', pointerEvents: 'none',
            }}
          >
            {tooltip(hover.port, hover.groupLabel)}
          </div>
        )}

        <div className="flex items-center gap-3 mt-3 flex-wrap ui-meta">
          {['up', 'down', 'dormant', 'unknown'].map((s) => (
            <span key={s} className="flex items-center gap-1">
              <span style={{ width: 9, height: 9, borderRadius: 2, background: PORT_COLORS[s], display: 'inline-block' }} />{s}
            </span>
          ))}
          <span className="flex items-center gap-1">
            <span style={{ width: 9, height: 9, borderRadius: 2, border: '1px solid var(--border)', display: 'inline-block' }} />no interface
          </span>
        </div>
      </Card>

      <Card className="p-5">
        <CardHeader
          title="Fans and power supplies"
          action={data.sensors_checked_at
            ? <span className="ui-meta">Checked {fmtRelative(new Date(data.sensors_checked_at * 1000).toISOString())}</span>
            : null}
        />
        {data.sensor_error && <p className="ui-help mt-2 mb-0">{data.sensor_error}</p>}
        {fans.length === 0 && psus.length === 0 ? (
          <p className="ui-meta mt-2 mb-0">
            The agent reports no fan or power-supply status (CISCO-ENVMON, HP-ICF, JUNIPER-MIB, ENTITY-MIB or FortiGate sensors).
          </p>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mt-3">
            <div className="flex flex-col gap-1.5">
              <p className="ui-eyebrow m-0">Fans</p>
              {fans.length ? fans.map((s, i) => <Sensor key={i} s={s} Icon={Fan} />) : <span className="ui-meta">None reported</span>}
            </div>
            <div className="flex flex-col gap-1.5">
              <p className="ui-eyebrow m-0">Power supplies</p>
              {psus.length ? psus.map((s, i) => <Sensor key={i} s={s} Icon={Plug} />) : <span className="ui-meta">None reported</span>}
            </div>
          </div>
        )}
      </Card>

      {data.other_interfaces?.length > 0 && (
        <Card className="p-5">
          <CardHeader title="Other interfaces" />
          <div className="flex flex-wrap gap-2 mt-3">
            {data.other_interfaces.map((p) => (
              <span key={p.interface} className="ui-meta flex items-center gap-1" title={tooltip(p, '')}>
                <span style={{ width: 8, height: 8, borderRadius: '50%', background: PORT_COLORS[p.status] || PORT_COLORS.unknown, display: 'inline-block' }} />
                {p.interface}
              </span>
            ))}
          </div>
        </Card>
      )}
    </div>
  )
}

import { fmtUptime } from '../../utils/format'

/**
 * How long this device has been in its current state.
 *
 * Two different measurements share the column, and conflating them would
 * be a lie, so each cell says which one it is showing:
 *
 *   device    the agent's own sysUpTime — real boot time, survives our
 *             outages, available only where SNMP answers.
 *   observed  how long *we* have seen the current state hold, from the
 *             recorded transitions. All we can offer for a ping-only
 *             host, and it resets if our own poller was restarted.
 *
 * A device that is down shows how long it has been down instead, which is
 * the number anyone looking at an offline row actually wants.
 */
export default function UptimeCell({ row, status }) {
  if (!row) {
    return <span style={{ color: 'var(--text-muted)' }}>—</span>
  }

  const state = status || row.status
  /* Resolved when the data was fetched, not here — see loadUptimes. */
  const sinceSeconds = row.state_seconds

  if (state === 'down') {
    return (
      <span className="flex flex-col leading-tight">
        <span className="ui-num text-[12px]" style={{ color: 'var(--danger)' }}>
          {sinceSeconds ? `down ${fmtUptime(sinceSeconds)}` : 'down'}
        </span>
        {sinceSeconds
          ? <span className="ui-meta">since we last saw it</span>
          : <span className="ui-meta">duration not yet recorded</span>}
      </span>
    )
  }

  // Device-reported boot time wins: it is the real answer, and it is not
  // reset by our own restarts the way the observed figure is.
  if (row.device_uptime_seconds != null) {
    return (
      <span className="flex flex-col leading-tight">
        <span className="ui-num text-[12px]" style={{ color: 'var(--text-primary)' }}>
          {fmtUptime(row.device_uptime_seconds)}
        </span>
        <span className="ui-meta">reported by device</span>
      </span>
    )
  }

  if (sinceSeconds) {
    return (
      <span className="flex flex-col leading-tight">
        <span className="ui-num text-[12px]" style={{ color: 'var(--text-primary)' }}>
          {fmtUptime(sinceSeconds)}
        </span>
        <span className="ui-meta">observed reachable</span>
      </span>
    )
  }

  return (
    <span className="flex flex-col leading-tight">
      <span style={{ color: 'var(--text-muted)' }}>—</span>
      <span className="ui-meta">not yet recorded</span>
    </span>
  )
}

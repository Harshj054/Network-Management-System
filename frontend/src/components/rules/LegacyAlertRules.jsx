import { useEffect, useState } from 'react'
import { Gauge, SlidersHorizontal } from 'lucide-react'
import { Link } from 'react-router-dom'
import api from '../../api'
import {
  Callout, EmptyState, ErrorState, SeverityBadge, TableContainer, TableFooter, TableSkeleton, friendlyError,
} from '../ui'

/* The pre-Thresholds alert rules, kept read-only for reference. Formerly the
   Alerts page's "Rules" tab; now a collapsible section of the Rules page. */
const METRIC_LABELS = {
  cpu_utilization: 'CPU utilisation', memory_utilization: 'Memory utilisation', uptime: 'Uptime',
}

export default function LegacyAlertRules() {
  const [state, setState] = useState({ data: null, error: null })
  useEffect(() => {
    api.get('/alerts/rules')
      .then((r) => setState({ data: r.data, error: null }))
      .catch((e) => setState({ data: null, error: friendlyError(e) }))
  }, [])
  return (
    <>
      <Callout tone="info" icon={Gauge} className="mb-3">
        Alert rules have moved to <Link to="/thresholds" style={{ color: 'var(--accent-text)' }}>Thresholds</Link>,
        which add per-interface and per-disk limits, four severities and set/reset points. The rules below were
        migrated there and are kept read-only for reference.
      </Callout>
      <TableContainer maxHeight="calc(100vh - 340px)">
        {state.error ? <ErrorState description={state.error} /> : !state.data ? <TableSkeleton rows={4} columns={3} /> : (
          <table className="ui-table">
            <thead><tr><th scope="col">Metric</th><th scope="col">Condition</th><th scope="col">Severity</th></tr></thead>
            <tbody>
              {state.data.length === 0
                ? <tr><td colSpan={3} style={{ height: 'auto' }}><EmptyState icon={SlidersHorizontal} title="No legacy rules" /></td></tr>
                : state.data.map((r) => (
                  <tr key={r.id}>
                    <td className="ui-cell-primary">{METRIC_LABELS[r.metric_name] || r.metric_name}</td>
                    <td className="ui-cell-mono ui-num">{r.operator} {r.threshold}</td>
                    <td><SeverityBadge severity={r.severity} /></td>
                  </tr>
                ))}
            </tbody>
          </table>
        )}
        <TableFooter left={state.data ? `${state.data.length} legacy rule${state.data.length === 1 ? '' : 's'}` : 'Loading…'} />
      </TableContainer>
    </>
  )
}

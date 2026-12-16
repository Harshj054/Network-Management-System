import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Target } from 'lucide-react'
import api from '../../api'
import { useRealtime } from '../../context/RealtimeContext'
import { fmtIst } from '../polling/polling'
import { Card, CardHeader, EmptyState, ErrorState, PanelSkeleton, TableContainer, Tag, friendlyError } from '../ui'
import { BudgetBar, SlaStateTag } from './SlaWidgets'
import { PERIOD_LABEL, fmtDuration, fmtPct, targetText } from './sla'
import LinkGroups from './LinkGroups'

/* The SLAs one device is held to, how it stands this period, and the link
   groups its interfaces belong to (Tasks 3.2, 3.3). */
export default function DeviceSla({ deviceId }) {
  const { slaVersion } = useRealtime() || {}
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)

  const load = useCallback(() => {
    api.get(`/sla/device/${deviceId}`)
      .then((r) => { setRows(r.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [deviceId])
  useEffect(() => { load() }, [load, slaVersion])

  return (
    <div className="space-y-5">
      <Card className="p-5">
        <CardHeader title="Service levels" />
        <p className="ui-meta mt-1 mb-3">This period so far; maintenance windows and unobserved time are left out.</p>
        {error ? <ErrorState description={error} onRetry={load} /> : !rows ? <PanelSkeleton /> : rows.length === 0 ? (
          <EmptyState icon={Target} title="No SLA covers this device"
                      description={<>Define one on the <Link to="/sla">Service levels</Link> page.</>} />
        ) : (
          <TableContainer>
            <table className="ui-table">
              <thead>
                <tr>
                  <th scope="col">SLA</th>
                  <th scope="col">Target</th>
                  <th scope="col" style={{ width: 120 }}>Standing</th>
                  <th scope="col">Compliance</th>
                  <th scope="col">Budget used</th>
                  <th scope="col">Remaining</th>
                  <th scope="col">Excluded</th>
                </tr>
              </thead>
              <tbody>
                {rows.flatMap((s) => {
                  const standings = s.standings?.length ? s.standings : [null]
                  return standings.map((st, i) => (
                    <tr key={`${s.id}-${st?.target || i}`} style={{ opacity: s.enabled ? 1 : 0.6 }}>
                      {i === 0 && (
                        <td className="ui-cell-primary" rowSpan={standings.length}>
                          {s.name}
                          <span className="ui-meta block">
                            {PERIOD_LABEL[s.period]} · {s.calendar === 'business' ? 'business hours' : '24 × 7'}
                          </span>
                          {s.period_start && (
                            <span className="ui-meta block">{fmtIst(s.period_start, true)} → {fmtIst(s.period_end, true)}</span>
                          )}
                          {!s.enabled && <Tag>Disabled</Tag>}
                        </td>
                      )}
                      {st ? (
                        <>
                          <td className="text-[12px]">{st.target_label}<span className="ui-meta block">{targetText(st)}</span></td>
                          <td><SlaStateTag state={st.state} /></td>
                          <td className="ui-num">{fmtPct(st.compliance_pct)}</td>
                          <td><BudgetBar used={st.budget_used_pct} /></td>
                          <td className="ui-num text-[12px]">{fmtDuration(st.budget_remaining_seconds)}</td>
                          <td className="ui-num text-[12px]">{st.excluded_seconds ? fmtDuration(st.excluded_seconds) : '—'}</td>
                        </>
                      ) : (
                        <td colSpan={6}><span className="ui-meta">Not evaluated yet</span></td>
                      )}
                    </tr>
                  ))
                })}
              </tbody>
            </table>
          </TableContainer>
        )}
      </Card>

      <Card className="p-5">
        <CardHeader title="Link groups" />
        <p className="ui-meta mt-1 mb-3">Groups that include one of this device’s interfaces.</p>
        <LinkGroups deviceId={deviceId} canWrite={false} version={slaVersion} />
      </Card>
    </div>
  )
}

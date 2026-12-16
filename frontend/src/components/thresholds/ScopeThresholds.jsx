import { useCallback, useEffect, useMemo, useState } from 'react'
import { BellOff, Gauge, Pencil } from 'lucide-react'
import api from '../../api'
import {
  Button, EmptyState, ErrorState, TableContainer, TableFooter, TableSkeleton, Tag, friendlyError,
} from '../ui'
import BindingDialog from './BindingDialog'
import { levelSummary, useCatalog } from './thresholds'

/**
 * Thresholds a scope sets for itself: the global defaults, critical devices,
 * a group or a branch. One row per metric; the device tab shows the result
 * of all of them together.
 */
export default function ScopeThresholds({ scopeType, scopeId = null, label, isAdmin = true, canEdit = true, inheritedHint }) {
  const catalog = useCatalog()
  const [bindings, setBindings] = useState(null)
  const [profiles, setProfiles] = useState([])
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)

  const load = useCallback(() => {
    const params = { scope_type: scopeType, ...(scopeId != null ? { scope_id: scopeId } : {}) }
    Promise.all([
      api.get('/thresholds/bindings', { params }),
      api.get('/thresholds/profiles'),
    ])
      .then(([b, p]) => { setBindings(b.data.filter((x) => !x.target)); setProfiles(p.data); setError(null) })
      .catch((e) => setError(friendlyError(e)))
  }, [scopeType, scopeId])
  useEffect(() => { load() }, [load])

  const byMetric = useMemo(() => Object.fromEntries((bindings || []).map((b) => [b.metric_name, b])), [bindings])
  const profileById = useMemo(() => Object.fromEntries(profiles.map((p) => [p.id, p])), [profiles])
  const metrics = catalog?.metrics || []
  const setCount = (bindings || []).length

  return (
    <>
      <TableContainer maxHeight="calc(100vh - 340px)">
        {error ? <ErrorState title="Unable to load thresholds" description={error} onRetry={load} />
          : !bindings || !catalog ? <TableSkeleton rows={6} columns={4} /> : metrics.length === 0
            ? <EmptyState icon={Gauge} title="No threshold metrics" /> : (
              <table className="ui-table">
                <thead>
                  <tr>
                    <th scope="col">Metric</th>
                    <th scope="col" style={{ width: 220 }}>Set here</th>
                    <th scope="col">Levels</th>
                    {canEdit && <th className="ui-cell-actions" scope="col">Actions</th>}
                  </tr>
                </thead>
                <tbody>
                  {metrics.map((m) => {
                    const b = byMetric[m.metric]
                    const p = b?.profile_id ? profileById[b.profile_id] : null
                    return (
                      <tr key={m.metric}>
                        <td className="ui-cell-primary">
                          {m.label}
                          <span className="ui-meta block">
                            {m.unit || 'count'}{m.label_kind ? ` · per ${m.label_kind}` : ''}{m.live_rate ? ' · live rate' : ''}
                          </span>
                        </td>
                        <td>
                          {!b ? <span className="ui-meta">Inherited</span>
                            : b.mode === 'disable'
                              ? <Tag tone="warning"><BellOff size={11} aria-hidden="true" /> Don&apos;t alarm</Tag>
                              : <Tag tone="accent">{b.profile_name || p?.name || `Profile #${b.profile_id}`}</Tag>}
                        </td>
                        <td className="text-[12px]">
                          {p ? levelSummary(p.levels, p.polarity, m.unit) : <span className="ui-meta">—</span>}
                        </td>
                        {canEdit && (
                          <td className="ui-cell-actions">
                            <Button size="sm" variant="ghost" icon={Pencil}
                                    onClick={() => setEditing({ metric: m.metric, own: b || null })}>
                              Change
                            </Button>
                          </td>
                        )}
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            )}
        <TableFooter left={bindings ? `${setCount} of ${metrics.length} metric${metrics.length === 1 ? '' : 's'} set at ${label}` : 'Loading…'} />
      </TableContainer>
      {editing && (
        <BindingDialog
          scope={{ scope_type: scopeType, scope_id: scopeId, target: null, label }}
          metric={editing.metric} catalog={catalog} own={editing.own} isAdmin={isAdmin}
          inherited={inheritedHint}
          onClose={() => setEditing(null)} onSaved={load}
        />
      )}
    </>
  )
}

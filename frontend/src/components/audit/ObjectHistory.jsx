import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { History, ShieldCheck } from 'lucide-react'
import api from '../../api'
import {
  Modal, Button, EmptyState, ErrorState, TableSkeleton, Callout,
} from '../ui'
import { fmtDateTime, fmtRelative } from '../../utils/format'
import EventDetail from './EventDetail'
import { OUTCOME_STYLE, actionIcon, describeAction } from './eventMeta'

/**
 * Everything ever recorded about one device, credential or rule.
 *
 * Opened from the object's own page rather than only from the Audit section,
 * because "what happened to this box?" is asked while looking at the box.
 * Routing that question through the Activity tab would mean filtering the
 * whole trail to get back to where the user already was.
 */
export default function ObjectHistory({
  open, onClose, objectType, objectId, label,
}) {
  const [events, setEvents] = useState([])
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const [expanded, setExpanded] = useState(() => new Set())

  const load = useCallback(async () => {
    if (!open || !objectId) return
    setLoading(true)
    try {
      const r = await api.get(
        `/audit/objects/${objectType}/${encodeURIComponent(objectId)}/history`
      )
      setEvents(r.data)
      setFailed(false)
      // Reset here rather than in a second effect on `open`: this already
      // runs whenever the dialog opens, and one fewer effect writing state
      // during render is one fewer cascading render.
      setExpanded(new Set())
    } catch {
      setEvents([])
      setFailed(true)
    } finally {
      setLoading(false)
    }
  }, [open, objectType, objectId])

  useEffect(() => { load() }, [load])

  const toggle = (seq) => setExpanded((prev) => {
    const next = new Set(prev)
    next.has(seq) ? next.delete(seq) : next.add(seq)
    return next
  })

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="xl"
      icon={History}
      title="Change history"
      description={label ? `Everything recorded for ${label}` : undefined}
      footer={<Button variant="ghost" onClick={onClose}>Close</Button>}
    >
      {loading ? (
        <TableSkeleton rows={6} columns={3} dense />
      ) : failed ? (
        <ErrorState
          title="Unable to load the history"
          description="The audit query could not be completed."
          onRetry={load}
        />
      ) : events.length === 0 ? (
        <div className="flex flex-col gap-3">
          {/* The distinction matters: no events is not proof nothing happened,
              because the trail only covers the period since it was switched
              on. Saying "no changes" would overstate it. */}
          <Callout tone="info" icon={ShieldCheck}>
            Nothing has been recorded for this object since the audit trail
            started. Changes made before then were not captured.
          </Callout>
          <EmptyState
            icon={History}
            title="No recorded changes"
            description="Edits, credential changes and deletions will appear here as they happen."
          />
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          <table className="ui-table ui-table-dense">
            <thead>
              <tr>
                <th scope="col" style={{ width: 150 }}>When</th>
                <th scope="col" style={{ width: 140 }}>Actor</th>
                <th scope="col">Action</th>
                <th scope="col" style={{ width: 86 }}>Outcome</th>
              </tr>
            </thead>
            <tbody>
              {events.map((e) => {
                const Icon = actionIcon(e.action)
                const isOpen = expanded.has(e.seq)
                return [
                  <tr
                    key={e.seq}
                    className="row-hover cursor-pointer"
                    onClick={() => toggle(e.seq)}
                  >
                    <td className="ui-num whitespace-nowrap" style={{ color: 'var(--text-muted)' }}>
                      <span title={fmtDateTime(e.occurred_at)}>
                        {fmtRelative(e.occurred_at)}
                      </span>
                    </td>
                    <td className="truncate" title={e.source_ip ? `from ${e.source_ip}` : undefined}>
                      {e.actor_name}
                    </td>
                    <td className="ui-cell-primary">
                      <span className="flex items-center gap-1.5">
                        <Icon size={13} className="shrink-0"
                          style={{ color: 'var(--text-muted)' }} aria-hidden="true" />
                        {describeAction(e.action)}
                      </span>
                    </td>
                    <td>
                      <span className="ui-badge"
                        style={OUTCOME_STYLE[e.outcome] || OUTCOME_STYLE.success}>
                        {e.outcome}
                      </span>
                    </td>
                  </tr>,
                  isOpen && (
                    <tr key={`${e.seq}-d`}>
                      <td colSpan={4} style={{ background: 'var(--bg-elevated)' }}>
                        <div className="p-3"><EventDetail event={e} /></div>
                      </td>
                    </tr>
                  ),
                ]
              })}
            </tbody>
          </table>
          <p className="ui-meta m-0">
            {events.length} event{events.length !== 1 ? 's' : ''} ·{' '}
            <Link to="/audit" style={{ color: 'var(--accent-text)' }}>
              open the full audit trail
            </Link>
          </p>
        </div>
      )}
    </Modal>
  )
}

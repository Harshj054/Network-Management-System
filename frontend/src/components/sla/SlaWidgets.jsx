import { Tag } from '../ui'
import { SLA_STATE } from './sla'

export function SlaStateTag({ state }) {
  const m = SLA_STATE[state] || SLA_STATE.no_data
  return <Tag tone={m.tone}>{m.label}</Tag>
}

/** Error budget used, as a bar: green, amber past the warning, red past 100 %. */
export function BudgetBar({ used, warnAt = 80, width = 120 }) {
  if (used === null || used === undefined) return <span className="ui-meta">—</span>
  const pct = Math.max(0, Math.min(used, 100))
  const color = used > 100 ? 'var(--danger)' : used >= warnAt ? 'var(--warning)' : 'var(--success)'
  return (
    <span className="inline-flex items-center gap-2" title={`${used.toFixed(1)}% of the error budget used`}>
      <span style={{ width, height: 6, borderRadius: 3, background: 'var(--bg-hover)', overflow: 'hidden', display: 'inline-block' }}>
        <span style={{ width: `${pct}%`, height: '100%', background: color, display: 'block' }} />
      </span>
      <span className="ui-num text-[12px]">{Math.round(used)}%</span>
    </span>
  )
}


/* SLA targets and link SLAs (Tasks 3.2, 3.3): shared bits. */

export const SLA_STATE = {
  ok: { tone: 'success', label: 'Within target' },
  warning: { tone: 'warning', label: 'At risk' },
  breached: { tone: 'danger', label: 'Breached' },
  no_data: { tone: 'neutral', label: 'No data' },
}

export const LINK_STATE = {
  up: { tone: 'success', label: 'All links up' },
  degraded: { tone: 'warning', label: 'Degraded' },
  down: { tone: 'danger', label: 'All links down' },
  unknown: { tone: 'neutral', label: 'Unknown' },
}

export const MEMBER_STATE = {
  up: { tone: 'success', label: 'Up' },
  down: { tone: 'danger', label: 'Down' },
  unknown: { tone: 'neutral', label: 'Unknown' },
}

export const PERIOD_LABEL = { week: 'Weekly', month: 'Monthly', quarter: 'Quarterly' }

export function fmtDuration(sec) {
  if (sec === null || sec === undefined) return '—'
  const neg = sec < 0
  let s = Math.round(Math.abs(sec))
  const d = Math.floor(s / 86400); s -= d * 86400
  const h = Math.floor(s / 3600); s -= h * 3600
  const m = Math.floor(s / 60)
  let out
  if (d) out = `${d} d ${h} h`
  else if (h) out = `${h} h ${m} min`
  else if (m) out = `${m} min`
  else out = `${s} s`
  return neg ? `−${out}` : out
}

export function fmtPct(v, digits = 3) {
  if (v === null || v === undefined) return '—'
  return `${Number(v).toFixed(digits).replace(/\.?0+$/, '')}%`
}

export function targetText(s) {
  if (s.target === 'availability') return `≥ ${s.target_pct}% available`
  const d = s.detail || {}
  return `${d.comparator ?? ''} ${d.target_value ?? ''} in ${s.target_pct}% of intervals`
}

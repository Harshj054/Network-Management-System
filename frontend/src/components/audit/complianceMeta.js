import {
  ShieldAlert, AlertTriangle, Info, CircleCheck, CircleSlash,
  CircleHelp, FileCheck2,
} from 'lucide-react'

/** Worst first, everywhere. One ordering so lists never disagree. */
export const SEVERITIES = ['critical', 'high', 'medium', 'low', 'info']
export const severityRank = (s) => {
  const i = SEVERITIES.indexOf(s)
  return i === -1 ? SEVERITIES.length : i
}

export const SEVERITY_STYLE = {
  critical: { background: 'var(--danger)', color: 'var(--on-danger)' },
  high: { background: 'var(--danger-dim)', color: 'var(--danger)' },
  medium: { background: 'var(--warning-dim)', color: 'var(--warning)' },
  low: { background: 'var(--bg-hover)', color: 'var(--text-secondary)' },
  info: { background: 'var(--bg-hover)', color: 'var(--text-muted)' },
}

/**
 * Status presentation.
 *
 * `waived` deliberately reads as neither pass nor fail: it is a failure
 * somebody has signed for. Giving it the success colour would hide it, and
 * giving it the danger colour would mean the waiver did nothing.
 */
export const STATUS_STYLE = {
  fail: { background: 'var(--danger-dim)', color: 'var(--danger)', icon: ShieldAlert, label: 'Failing' },
  error: { background: 'var(--danger-dim)', color: 'var(--danger)', icon: CircleHelp, label: 'Not evaluated' },
  warn: { background: 'var(--warning-dim)', color: 'var(--warning)', icon: AlertTriangle, label: 'Warning' },
  waived: { background: 'var(--accent-dim)', color: 'var(--accent-text)', icon: FileCheck2, label: 'Accepted' },
  skip: { background: 'var(--bg-hover)', color: 'var(--text-muted)', icon: CircleSlash, label: 'Not checked' },
  pass: { background: 'var(--success-dim)', color: 'var(--success)', icon: CircleCheck, label: 'Passing' },
}

export const STATUS_ORDER = ['error', 'fail', 'warn', 'waived', 'skip', 'pass']
export const statusRank = (s) => {
  const i = STATUS_ORDER.indexOf(s)
  return i === -1 ? STATUS_ORDER.length : i
}

/** The statuses a person is normally looking for. */
export const OPEN_STATUSES = ['fail', 'error', 'warn']

export function isOpen(status) {
  return OPEN_STATUSES.includes(status)
}

/**
 * Group findings by their check, worst check first.
 *
 * Grouping is not cosmetic: one check can report hundreds of objects, and a
 * flat list of them buries the twenty-six other checks entirely.
 */
export function groupByCheck(findings) {
  const groups = new Map()
  for (const f of findings) {
    if (!groups.has(f.check_id)) {
      groups.set(f.check_id, {
        checkId: f.check_id,
        title: f.title,
        severity: f.severity,
        expected: f.expected,
        tags: f.tags || [],
        findings: [],
      })
    }
    const g = groups.get(f.check_id)
    g.findings.push(f)
    if (statusRank(f.status) < statusRank(g.status ?? 'pass')) g.status = f.status
  }
  return [...groups.values()].sort(
    (a, b) =>
      statusRank(a.status) - statusRank(b.status) ||
      severityRank(a.severity) - severityRank(b.severity) ||
      a.checkId.localeCompare(b.checkId)
  )
}

/** Control references present across a finding set, for the tag filter. */
export function tagsFrom(findings) {
  const seen = new Set()
  for (const f of findings) for (const t of f.tags || []) seen.add(t)
  return [...seen].sort()
}

export const SEVERITY_ICON = {
  critical: ShieldAlert, high: ShieldAlert, medium: AlertTriangle,
  low: Info, info: Info,
}

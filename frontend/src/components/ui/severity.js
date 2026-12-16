/**
 * The four alarm severities (RFP #11), coloured the same everywhere:
 * critical red, major orange, minor amber, warning yellow-grey. Info is
 * not an alarm and is neutral.
 *
 * Orange and yellow-grey have no token of their own; they are mixed from
 * the danger/warning/text tokens so both themes stay legible.
 */
export const SEVERITY_ORDER = ['critical', 'major', 'minor', 'warning']

export const SEVERITY_META = {
  critical: {
    label: 'Critical', rank: 4,
    bg: 'var(--danger-dim)', fg: 'var(--danger)', bar: 'var(--danger)',
  },
  major: {
    label: 'Major', rank: 3,
    bg: 'color-mix(in srgb, var(--danger-dim) 50%, var(--warning-dim))',
    fg: 'color-mix(in srgb, var(--danger) 60%, var(--warning))',
    bar: 'color-mix(in srgb, var(--danger) 60%, var(--warning))',
  },
  minor: {
    label: 'Minor', rank: 2,
    bg: 'var(--warning-dim)', fg: 'var(--warning)', bar: 'var(--warning)',
  },
  warning: {
    label: 'Warning', rank: 1,
    bg: 'var(--bg-hover)',
    fg: 'color-mix(in srgb, var(--warning) 45%, var(--text-secondary))',
    bar: 'color-mix(in srgb, var(--warning) 45%, var(--text-muted))',
  },
  info: {
    label: 'Info', rank: 0,
    bg: 'var(--bg-hover)', fg: 'var(--text-secondary)', bar: 'var(--text-muted)',
  },
}

/** Legacy spellings, as the backend's Severity.parse reads them. */
const ALIASES = { error: 'major', err: 'major', crit: 'critical', warn: 'warning' }

export function severityKey(s) {
  const k = String(s || '').toLowerCase()
  return SEVERITY_META[k] ? k : (ALIASES[k] || 'info')
}

export function severityMeta(s) {
  return SEVERITY_META[severityKey(s)]
}

export function severityRank(s) {
  return severityMeta(s).rank
}

/** The worst of several severities, or null. */
export function worstSeverity(list) {
  let best = null
  for (const s of list || []) {
    if (!s) continue
    if (best === null || severityRank(s) > severityRank(best)) best = s
  }
  return best
}


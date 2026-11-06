/**
 * One vocabulary for every state the platform can report.
 *
 * Colours come from the existing semantic tokens — this only guarantees that
 * "down" looks identical on the dashboard, in inventory and in the alert
 * console instead of each page inventing its own pill.
 */
/* Badge text is 10.5px/600 on a tinted ground, so the foreground has to be the
   text-safe variant of each hue — the raw --accent is only ~3:1 on its own dim
   fill in light theme, and --text-muted on --bg-hover is borderline. */
const TONES = {
  success: { bg: 'var(--success-dim)', fg: 'var(--success)' },
  danger: { bg: 'var(--danger-dim)', fg: 'var(--danger)' },
  warning: { bg: 'var(--warning-dim)', fg: 'var(--warning)' },
  accent: { bg: 'var(--accent-dim)', fg: 'var(--accent-text)' },
  neutral: { bg: 'var(--bg-hover)', fg: 'var(--text-secondary)' },
}

/* The bare dot carries no text, so it uses the saturated identity colour
   rather than the darkened text variant. */
const DOT_FG = {
  success: 'var(--success)',
  danger: 'var(--danger)',
  warning: 'var(--warning)',
  accent: 'var(--accent)',
  neutral: 'var(--text-muted)',
}

// Canonical status → tone + display label.
const STATUS = {
  // reachability
  up: ['success', 'Online'],
  online: ['success', 'Online'],
  down: ['danger', 'Offline'],
  offline: ['danger', 'Offline'],
  unknown: ['warning', 'Unknown'],
  // lifecycle
  active: ['success', 'Active'],
  inactive: ['neutral', 'Inactive'],
  running: ['accent', 'Running'],
  pending: ['warning', 'Pending'],
  closed: ['neutral', 'Closed'],
  resolved: ['success', 'Resolved'],
  open: ['danger', 'Open'],
  // outcome
  success: ['success', 'Success'],
  healthy: ['success', 'Healthy'],
  ok: ['success', 'OK'],
  failed: ['danger', 'Failed'],
  error: ['danger', 'Error'],
  critical: ['danger', 'Critical'],
  warning: ['warning', 'Warning'],
  info: ['accent', 'Info'],
  // toggles
  on: ['success', 'On'],
  off: ['neutral', 'Off'],
  changed: ['warning', 'Changed'],
  same: ['neutral', 'Same'],
}

export function statusTone(status) {
  const entry = STATUS[String(status ?? '').toLowerCase()]
  return entry ? entry[0] : 'neutral'
}

export default function StatusBadge({
  status,
  label,
  tone,
  dot = true,
  icon: Icon,
  size = 'md',
  className = '',
  ...rest
}) {
  const key = String(status ?? '').toLowerCase()
  const entry = STATUS[key]
  const resolvedTone = tone || (entry ? entry[0] : 'neutral')
  const text = label ?? (entry ? entry[1] : (status ?? 'N/A'))
  const t = TONES[resolvedTone] || TONES.neutral

  return (
    <span
      className={`ui-badge ${size === 'lg' ? 'ui-badge-lg' : ''} ${className}`}
      style={{ background: t.bg, color: t.fg }}
      {...rest}
    >
      {Icon ? <Icon size={11} aria-hidden="true" /> : dot && <span className="ui-badge-dot" />}
      {text}
    </span>
  )
}

/** Neutral, non-status pill — credential types, protocols, counts. */
export function Tag({ tone = 'neutral', children, className = '', ...rest }) {
  const t = TONES[tone] || TONES.neutral
  return (
    <span
      className={`ui-badge ${className}`}
      style={{ background: t.bg, color: t.fg }}
      {...rest}
    >
      {children}
    </span>
  )
}

/** Bare status dot for dense rows where a full pill would be noise. */
export function StatusDot({ status, pulse = false, size = 8, title }) {
  const tone = statusTone(status)
  return (
    <span
      title={title || String(status ?? 'unknown')}
      className={pulse ? 'anim-pulse' : ''}
      style={{
        display: 'inline-block',
        width: size,
        height: size,
        borderRadius: '50%',
        flexShrink: 0,
        background: DOT_FG[tone] || DOT_FG.neutral,
      }}
    />
  )
}

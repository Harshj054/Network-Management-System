import { Inbox, AlertTriangle, RotateCcw } from 'lucide-react'
import Button from './Button'

/**
 * Empty state. Always says what is missing and, where possible, offers the
 * action that resolves it — a bare blank table is never acceptable.
 */
export function EmptyState({
  icon: Icon = Inbox,
  title = 'Nothing to show',
  description,
  action,
  className = '',
}) {
  return (
    <div className={`ui-empty ${className}`}>
      <span className="ui-empty-icon"><Icon size={20} aria-hidden="true" /></span>
      <p className="ui-empty-title">{title}</p>
      {description && <p className="ui-empty-desc">{description}</p>}
      {action && <div className="mt-3.5">{action}</div>}
    </div>
  )
}

/**
 * Error state. Shows a readable sentence and a retry affordance; the raw
 * exception is deliberately not rendered.
 */
export function ErrorState({
  title = 'Something went wrong',
  description = 'The request could not be completed. Please try again.',
  onRetry,
  retryLabel = 'Retry',
  className = '',
}) {
  return (
    <div className={`ui-empty ${className}`}>
      <span
        className="ui-empty-icon"
        style={{ background: 'var(--danger-dim)', borderColor: 'var(--danger)', color: 'var(--danger)' }}
      >
        <AlertTriangle size={20} aria-hidden="true" />
      </span>
      <p className="ui-empty-title">{title}</p>
      <p className="ui-empty-desc">{description}</p>
      {onRetry && (
        <div className="mt-3.5">
          <Button variant="secondary" size="sm" icon={RotateCcw} onClick={onRetry}>
            {retryLabel}
          </Button>
        </div>
      )}
    </div>
  )
}

/** Inline banner for a form-level or panel-level message. */
export function Callout({ tone = 'danger', icon: Icon, children, className = '' }) {
  const tones = {
    danger: { bg: 'var(--danger-dim)', border: 'var(--danger)', fg: 'var(--danger)' },
    warning: { bg: 'var(--warning-dim)', border: 'var(--warning)', fg: 'var(--warning)' },
    success: { bg: 'var(--success-dim)', border: 'var(--success)', fg: 'var(--success)' },
    info: { bg: 'var(--accent-dim)', border: 'var(--accent)', fg: 'var(--accent-text)' },
  }
  const t = tones[tone] || tones.info
  return (
    <div
      className={`ui-callout ${className}`}
      role={tone === 'danger' ? 'alert' : undefined}
      style={{ background: t.bg, borderColor: t.border, color: t.fg }}
    >
      {Icon && <Icon size={15} className="shrink-0 mt-px" aria-hidden="true" />}
      <span className="min-w-0">{children}</span>
    </div>
  )
}

/**
 * Turns an Axios/network failure into a sentence a user can act on.
 * Backend detail strings are surfaced only when they are short and free of
 * stack-trace markers, so internals never leak into the UI.
 */
export function friendlyError(err, fallback = 'The request could not be completed. Please try again.') {
  const detail = err?.response?.data?.detail
  const text = typeof detail === 'string'
    ? detail
    : Array.isArray(detail)
      ? (detail[0]?.msg ?? '')
      : ''

  if (text && text.length <= 160 && !/traceback|\bat \/|\.py:|Exception:/i.test(text)) {
    return text
  }
  if (err?.response?.status === 403) return 'You do not have permission to perform this action.'
  if (err?.response?.status === 404) return 'The requested item no longer exists.'
  if (err?.response?.status >= 500) return 'The server could not process the request. Please try again.'
  if (err?.code === 'ERR_NETWORK') return 'Cannot reach the server. Check your connection and retry.'
  return fallback
}

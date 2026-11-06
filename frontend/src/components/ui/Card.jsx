/**
 * Panel surface. `interactive` opts a card into hover/focus affordances and
 * makes it keyboard-operable — cards that merely display data stay inert.
 */
export default function Card({
  interactive = false,
  onClick,
  className = '',
  style,
  children,
  ...rest
}) {
  const clickable = interactive && typeof onClick === 'function'
  return (
    <div
      className={`card-glass ${clickable ? 'is-interactive' : ''} ${className}`}
      style={style}
      onClick={onClick}
      role={clickable ? 'button' : undefined}
      tabIndex={clickable ? 0 : undefined}
      onKeyDown={clickable ? (e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onClick(e) }
      } : undefined}
      {...rest}
    >
      {children}
    </div>
  )
}

/** Card heading row: eyebrow label on the left, optional control on the right. */
export function CardHeader({ title, action, className = '' }) {
  return (
    <div className={`flex items-center justify-between gap-3 ${className}`}>
      <p className="ui-eyebrow">{title}</p>
      {action}
    </div>
  )
}

/**
 * Dashboard metric tile: icon, label, large value, supporting context and an
 * optional trend/status slot.
 */
export function MetricCard({
  label,
  value,
  sub,
  icon: Icon,
  iconColor,
  valueColor,
  trend,
  onClick,
  className = '',
}) {
  return (
    <Card interactive={Boolean(onClick)} onClick={onClick} className={`p-4 ${className}`}>
      <div className="flex items-center justify-between gap-2 mb-2.5">
        <span className="ui-eyebrow truncate">{label}</span>
        {Icon && (
          <span
            className="flex items-center justify-center shrink-0"
            style={{
              width: 26, height: 26, borderRadius: 'var(--r-md)',
              background: 'var(--bg-elevated)',
              color: iconColor || 'var(--text-muted)',
            }}
          >
            <Icon size={14} aria-hidden="true" />
          </span>
        )}
      </div>
      <p
        className="ui-num font-semibold leading-none"
        style={{ fontSize: 26, color: valueColor || 'var(--text-primary)' }}
      >
        {value}
      </p>
      <div className="flex items-center justify-between gap-2 mt-2 min-h-[16px]">
        {sub ? <span className="ui-meta truncate">{sub}</span> : <span />}
        {trend}
      </div>
    </Card>
  )
}

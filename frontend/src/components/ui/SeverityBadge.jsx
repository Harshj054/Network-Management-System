import { severityMeta } from './severity'

export default function SeverityBadge({ severity, label, size = 'md', className = '', ...rest }) {
  const m = severityMeta(severity)
  return (
    <span
      className={`ui-badge ${size === 'lg' ? 'ui-badge-lg' : ''} ${className}`}
      style={{ background: m.bg, color: m.fg }}
      {...rest}
    >
      <span className="ui-badge-dot" />
      {label ?? m.label}
    </span>
  )
}

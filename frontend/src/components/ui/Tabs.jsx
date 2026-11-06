/**
 * Segmented control — for switching a filter or a small view within a page.
 *
 * @param {Array<{key, label, count, icon}>} items
 */
export function SegmentedControl({ items, value, onChange, ariaLabel, className = '' }) {
  return (
    <div className={`ui-segmented ${className}`} role="tablist" aria-label={ariaLabel}>
      {items.map((item) => (
        <button
          key={item.key}
          type="button"
          role="tab"
          aria-selected={value === item.key}
          className="ui-segmented-item"
          title={item.title}
          onClick={() => onChange(item.key)}
        >
          {item.icon && <item.icon size={13} aria-hidden="true" />}
          {item.label}
          {item.count !== undefined && (
            <span className="ui-segmented-count ui-num">{item.count}</span>
          )}
        </button>
      ))}
    </div>
  )
}

/** Underline tabs — for switching major sections of a page. */
export function Tabs({ items, value, onChange, ariaLabel, className = '' }) {
  return (
    <div className={`ui-tabs ${className}`} role="tablist" aria-label={ariaLabel}>
      {items.map((item) => (
        <button
          key={item.key}
          type="button"
          role="tab"
          aria-selected={value === item.key}
          className="ui-tab"
          onClick={() => onChange(item.key)}
        >
          {item.icon && <item.icon size={14} aria-hidden="true" />}
          {item.label}
          {item.count !== undefined && (
            <span className="ui-segmented-count ui-num">{item.count}</span>
          )}
        </button>
      ))}
    </div>
  )
}

/** Lightweight hover/focus tooltip. */
export function Tooltip({ content, children, className = '' }) {
  return (
    <span className={`ui-tip ${className}`}>
      {children}
      <span className="ui-tip-body" role="tooltip">{content}</span>
    </span>
  )
}

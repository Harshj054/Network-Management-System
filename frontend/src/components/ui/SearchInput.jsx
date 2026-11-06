import { Search, X } from 'lucide-react'

/** Search field with leading icon and a clear affordance once it has a value. */
export default function SearchInput({
  value,
  onChange,
  onClear,
  placeholder = 'Search…',
  className = '',
  style,
  ariaLabel,
  ...rest
}) {
  return (
    <div className={`ui-search ${className}`} style={style}>
      <Search size={14} aria-hidden="true" />
      <input
        type="search"
        className="ui-input"
        value={value}
        onChange={(e) => onChange?.(e.target.value)}
        placeholder={placeholder}
        aria-label={ariaLabel || placeholder}
        style={value ? { paddingRight: 30 } : undefined}
        {...rest}
      />
      {value && (
        <button
          type="button"
          className="ui-search-clear"
          onClick={() => (onClear ? onClear() : onChange?.(''))}
          aria-label="Clear search"
          title="Clear search"
        >
          <X size={13} />
        </button>
      )}
    </div>
  )
}

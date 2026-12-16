import { Search, X } from 'lucide-react'

/**
 * Search field with leading icon and a clear affordance once it has a value.
 *
 * With `onSearch`, a Search button is added beside the field; clicking it or
 * pressing Enter calls `onSearch(value)`.
 */
export default function SearchInput({
  value,
  onChange,
  onClear,
  onSearch,
  searchLabel = 'Search',
  searchAriaLabel,
  submitClassName = '',
  placeholder = 'Search…',
  className = '',
  style,
  ariaLabel,
  ...rest
}) {
  const field = (
    <div className={onSearch ? 'ui-search flex-1 min-w-0' : `ui-search ${className}`} style={onSearch ? undefined : style}>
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

  if (!onSearch) return field

  return (
    <form
      role="search"
      className={`ui-search-group ${className}`}
      style={style}
      onSubmit={(e) => { e.preventDefault(); onSearch(value) }}
    >
      {field}
      <button
        type="submit"
        className={`ui-btn ui-btn-primary ui-search-submit ${submitClassName}`.trim()}
        aria-label={searchAriaLabel || searchLabel}
      >
        <Search size={14} aria-hidden="true" />
        {searchLabel}
      </button>
    </form>
  )
}

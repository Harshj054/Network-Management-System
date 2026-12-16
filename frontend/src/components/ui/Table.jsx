import { ChevronUp, ChevronDown, ChevronsUpDown } from 'lucide-react'

/**
 * Shell for a data table: a bordered surface with its own scroll container so
 * wide tables scroll internally instead of pushing the page sideways.
 */
export default function TableContainer({
  children,
  footer,
  maxHeight,
  attached = false,
  fill = false,
  className = '',
  scrollRef,
}) {
  // `fill` makes the card consume the space its parent leaves, so the table
  // bottom lands on the viewport bottom. The alternative — maxHeight with a
  // calc() guess at the header/toolbar/footer height — is wrong by whatever
  // the guess missed, which shows up as dead space under the card.
  const cardStyle = {
    ...(attached ? { borderTopLeftRadius: 0, borderTopRightRadius: 0 } : null),
    ...(fill ? { display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 } : null),
  }

  return (
    <div className={`card-table ${className}`} style={cardStyle}>
      <div
        ref={scrollRef}
        className="ui-table-scroll"
        style={{
          // minHeight:0 is what actually lets a flex child shrink below its
          // content height and scroll internally.
          ...(fill ? { flex: 1, minHeight: 0 } : { maxHeight }),
          borderRadius: attached
            ? '0 0 var(--r-lg) var(--r-lg)'
            : 'var(--r-lg)',
        }}
      >
        {children}
      </div>
      {footer}
    </div>
  )
}

/** Toolbar strip that sits directly above a table (search, filters, actions). */
export function TableToolbar({ children, className = '' }) {
  return <div className={`ui-toolbar ${className}`}>{children}</div>
}

/** Result count / context strip below a table. */
export function TableFooter({ left, right }) {
  return (
    <div className="ui-table-footer">
      <span>{left}</span>
      {right && <span>{right}</span>}
    </div>
  )
}

/**
 * Sortable column header. Renders the three-state sort affordance and
 * announces the current direction to assistive technology.
 */
export function SortHeader({ label, columnKey, sortKey, sortDir, onSort, align, width }) {
  const active = sortKey === columnKey
  return (
    <th
      className="is-sortable"
      style={{ width, textAlign: align }}
      onClick={() => onSort(columnKey)}
      aria-sort={active ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSort(columnKey) }
      }}
      tabIndex={0}
      scope="col"
    >
      <span
        className="flex items-center gap-1.5"
        style={{ justifyContent: align === 'right' ? 'flex-end' : undefined }}
      >
        {label}
        {active
          ? (sortDir === 'asc'
            ? <ChevronUp size={12} style={{ color: 'var(--accent-text)' }} aria-hidden="true" />
            : <ChevronDown size={12} style={{ color: 'var(--accent-text)' }} aria-hidden="true" />)
          : <ChevronsUpDown size={12} style={{ opacity: 0.5 }} aria-hidden="true" />}
      </span>
    </th>
  )
}

/**
 * Renders a value, falling back to a muted "N/A" so a null or undefined
 * field never reaches the user as raw text or an empty cell.
 */
export function Value({ children, fallback = 'N/A', mono = false }) {
  // Whitespace-only counts as empty. An SNMP agent that has never had
  // sysLocation set often answers with a single space rather than an empty
  // string, and " " is truthy -- it renders as a blank cell with no
  // fallback, which is the one outcome this component exists to prevent.
  const text = typeof children === 'string' ? children.trim() : children
  const empty =
    text === null ||
    text === undefined ||
    text === '' ||
    text === 'null' ||
    text === 'undefined'

  if (empty) {
    return <span style={{ color: 'var(--text-muted)' }}>{fallback}</span>
  }
  return mono ? <span className="font-mono">{text}</span> : text
}

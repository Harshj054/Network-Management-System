import { ChevronDown, ChevronsDown, ChevronUp } from 'lucide-react'

/**
 * The scope control under a topology canvas.
 *
 * It sits below the view rather than over it so it never covers a node, and it
 * states the whole truth — shown, total, and how many links are being drawn —
 * because a canvas that silently holds devices back would otherwise read as an
 * inventory that is missing them.
 */
export default function MoreBar({
  shown, total, links, step, onMore, onAll, onLess, noun = 'device',
}) {
  const hidden = Math.max(total - shown, 0)
  const expanded = hidden === 0 && total > step

  return (
    <div className="tmap-morebar">
      <span className="ui-meta tmap-morebar-count">
        Showing <strong>{shown}</strong> of {total} {noun}
        {total === 1 ? '' : 's'}
        {links != null && <> · {links} link{links === 1 ? '' : 's'} drawn</>}
      </span>

      <div className="tmap-morebar-actions">
        {hidden > 0 && (
          <button type="button" className="ui-btn ui-btn-sm ui-btn-primary" onClick={onMore}>
            <ChevronDown size={13} aria-hidden="true" />
            See more
            <span className="tmap-morebar-step">+{Math.min(step, hidden)}</span>
          </button>
        )}
        {hidden > step && (
          <button type="button" className="ui-btn ui-btn-sm" onClick={onAll}>
            <ChevronsDown size={13} aria-hidden="true" />
            Show all {total}
          </button>
        )}
        {expanded && (
          <button type="button" className="ui-btn ui-btn-sm" onClick={onLess}>
            <ChevronUp size={13} aria-hidden="true" />
            Show fewer
          </button>
        )}
      </div>
    </div>
  )
}

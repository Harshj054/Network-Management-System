import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { MoreVertical } from 'lucide-react'

/**
 * Kebab menu for secondary row actions.
 *
 * Rendered into a portal and positioned against the trigger, so it is never
 * clipped by a table's scroll container. Primary actions stay visible in the
 * row; only secondary ones belong in here.
 *
 * @param {Array<{key,label,icon,onSelect,danger,disabled,separatorBefore,hint,active}>} items
 *   hint: a short value shown on the right (a count); active: marks the current choice.
 * @param trigger  optional content for the button in place of the ⋮ icon,
 *   with triggerClassName / triggerProps for its styling (e.g. a tab).
 */
export default function ActionMenu({
  items = [], label = 'More actions', align = 'right', trigger, triggerClassName, triggerProps,
}) {
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState(null)
  const triggerRef = useRef(null)
  const menuRef = useRef(null)

  useEffect(() => {
    if (!open) return

    const place = () => {
      const rect = triggerRef.current?.getBoundingClientRect()
      if (!rect) return
      setPos({
        top: rect.bottom + 6,
        left: align === 'right' ? rect.right : rect.left,
      })
    }
    place()

    const onDocDown = (e) => {
      if (
        !menuRef.current?.contains(e.target) &&
        !triggerRef.current?.contains(e.target)
      ) setOpen(false)
    }
    const onKey = (e) => { if (e.key === 'Escape') { setOpen(false); triggerRef.current?.focus() } }

    document.addEventListener('mousedown', onDocDown)
    document.addEventListener('keydown', onKey)
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, true)
    return () => {
      document.removeEventListener('mousedown', onDocDown)
      document.removeEventListener('keydown', onKey)
      window.removeEventListener('resize', place)
      window.removeEventListener('scroll', place, true)
    }
  }, [open, align])

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className={trigger ? triggerClassName : 'ui-icon-btn ui-icon-btn-sm'}
        {...triggerProps}
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        title={label}
        onClick={(e) => { e.stopPropagation(); setOpen((o) => !o) }}
      >
        {trigger ?? <MoreVertical size={15} />}
      </button>

      {open && pos && createPortal(
        <div
          ref={menuRef}
          className="ui-menu"
          role="menu"
          onClick={(e) => e.stopPropagation()}
          style={{
            position: 'fixed',
            top: pos.top,
            left: align === 'right' ? undefined : pos.left,
            right: align === 'right' ? `calc(100vw - ${pos.left}px)` : undefined,
            zIndex: 150,
          }}
        >
          {items.map((item, i) => (
            <div key={item.key ?? item.label ?? i}>
              {item.separatorBefore && <div className="ui-menu-sep" role="separator" />}
              <button
                type="button"
                role="menuitem"
                className={`ui-menu-item ${item.danger ? 'is-danger' : ''} ${item.active ? 'is-active' : ''}`}
                aria-current={item.active ? 'true' : undefined}
                disabled={item.disabled}
                onClick={() => { setOpen(false); item.onSelect?.() }}
              >
                {item.icon && <item.icon size={14} aria-hidden="true" />}
                {item.label}
                {item.hint != null && <span className="ui-menu-hint">{item.hint}</span>}
              </button>
            </div>
          ))}
        </div>,
        document.body
      )}
    </>
  )
}

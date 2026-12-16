import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { X } from 'lucide-react'
import Button from './Button'

const WIDTHS = { sm: 420, md: 520, lg: 720, xl: 940 }

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

/**
 * Every dialog currently open, oldest first.
 *
 * Needed because each open dialog registers its key handler on `document`,
 * and two listeners on the *same* node are not separated by
 * stopPropagation -- only stopImmediatePropagation would do that, and that
 * depends on registration order rather than on which dialog is on top. So
 * one Escape ran both handlers and closed a dialog together with the one
 * stacked above it: opening a device's change history from its dossier and
 * pressing Escape once dismissed both. Reproduced in a browser, 2 overlays
 * to 0 on a single keypress.
 *
 * With the stack, each handler asks whether it is topmost and ignores the
 * key if it is not. Tab trapping is gated the same way, so the dialog
 * underneath cannot drag focus out of the one above it.
 */
const stack = []

/**
 * Application dialog.
 *
 * Handles the accessibility plumbing every dialog needs and none of them
 * previously had: Escape to dismiss, focus moved into the dialog on open and
 * restored on close, Tab kept inside the dialog, background scroll locked,
 * and a labelled `role="dialog"`.
 *
 * `placement="right"` docks it to the right edge at full height (a drawer).
 */
export default function Modal({
  open,
  onClose,
  title,
  description,
  size = 'md',
  footer,
  children,
  closeOnOverlay = true,
  icon: Icon,
  iconTone,
  placement = 'center',
}) {
  const panelRef = useRef(null)
  const restoreRef = useRef(null)
  const titleId = useId()
  const descId = useId()

  /* Callers pass `onClose` as an inline arrow, so its identity changes on
     every render of the parent. The effect below must not depend on it:
     re-running it mid-edit re-fires the "focus the first field" step and
     rips the caret out of whatever input is being typed into. Holding the
     latest callback in a ref keeps the Escape handler current while the
     effect stays tied to `open` alone. */
  const onCloseRef = useRef(onClose)
  useEffect(() => { onCloseRef.current = onClose })

  useEffect(() => {
    if (!open) return

    const self = {}
    stack.push(self)
    const isTopmost = () => stack[stack.length - 1] === self

    restoreRef.current = document.activeElement
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'

    // Move focus into the dialog once it has painted.
    const raf = requestAnimationFrame(() => {
      const panel = panelRef.current
      if (!panel) return
      const first = panel.querySelector(FOCUSABLE)
      ;(first || panel).focus()
    })

    const onKeyDown = (e) => {
      // Only the dialog on top reacts. Without this the dialog underneath
      // closes at the same time.
      if (!isTopmost()) return
      if (e.key === 'Escape') {
        e.stopPropagation()
        onCloseRef.current?.()
        return
      }
      if (e.key !== 'Tab') return
      const panel = panelRef.current
      if (!panel) return
      const items = Array.from(panel.querySelectorAll(FOCUSABLE))
        .filter((el) => el.offsetParent !== null)
      if (items.length === 0) return
      const first = items[0]
      const last = items[items.length - 1]
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault(); last.focus()
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault(); first.focus()
      }
    }

    document.addEventListener('keydown', onKeyDown, true)
    return () => {
      cancelAnimationFrame(raf)
      document.removeEventListener('keydown', onKeyDown, true)
      const at = stack.indexOf(self)
      if (at !== -1) stack.splice(at, 1)
      // Only the last dialog out restores scrolling. A nested dialog
      // closing would otherwise hand the body back its pre-nesting value,
      // which is 'hidden' from the dialog still open -- harmless by luck
      // today, wrong the moment the outer one opens without locking.
      if (stack.length === 0) document.body.style.overflow = prevOverflow
      restoreRef.current?.focus?.()
    }
  }, [open])

  if (!open) return null

  return createPortal(
    <div
      className={placement === 'right' ? 'ui-overlay ui-overlay-drawer' : 'ui-overlay'}
      /* No per-depth z-index: portals append to <body> in mount order, so
         a dialog opened from another already paints above it. */
      onMouseDown={(e) => {
        if (closeOnOverlay && e.target === e.currentTarget) onClose?.()
      }}
    >
      <div
        ref={panelRef}
        className={placement === 'right' ? 'ui-modal ui-drawer' : 'ui-modal'}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descId : undefined}
        tabIndex={-1}
        style={{ maxWidth: WIDTHS[size] || WIDTHS.md }}
      >
        <div className="ui-modal-header">
          <div className="flex items-start gap-3 min-w-0">
            {Icon && (
              <span
                className="flex items-center justify-center shrink-0"
                style={{
                  width: 32, height: 32, borderRadius: 'var(--r-md)',
                  background: iconTone === 'danger' ? 'var(--danger-dim)' : 'var(--accent-dim)',
                  color: iconTone === 'danger' ? 'var(--danger)' : 'var(--accent)',
                }}
              >
                <Icon size={16} aria-hidden="true" />
              </span>
            )}
            <div className="min-w-0">
              <h2 id={titleId} className="ui-section-title" style={{ fontSize: 15 }}>{title}</h2>
              {description && (
                <p id={descId} className="ui-page-subtitle" style={{ fontSize: 12 }}>{description}</p>
              )}
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="ui-icon-btn ui-icon-btn-sm shrink-0"
            aria-label="Close dialog"
            title="Close"
          >
            <X size={16} />
          </button>
        </div>

        <div className="ui-modal-body">{children}</div>

        {footer && <div className="ui-modal-footer">{footer}</div>}
      </div>
    </div>,
    document.body
  )
}

/**
 * Confirmation for destructive or otherwise irreversible actions.
 * Defaults to the danger treatment so a "delete" prompt can never be mistaken
 * for a routine one.
 */
/**
 * `confirmText`, when given, must be typed exactly before the confirm button
 * is enabled. Kept for actions that destroy a lot at once.
 */
export function ConfirmDialog(props) {
  // Mounted only while open, so the typed confirmation starts empty every time.
  if (!props.open) return null
  return <ConfirmDialogBody {...props} />
}

function ConfirmDialogBody({
  open,
  onClose,
  onConfirm,
  title = 'Are you sure?',
  message,
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  tone = 'danger',
  loading = false,
  icon,
  confirmText,
}) {
  const [typed, setTyped] = useState('')
  const inputId = useId()
  const blocked = Boolean(confirmText) && typed.trim() !== confirmText
  const submit = () => { if (!blocked && !loading) onConfirm() }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={title}
      size="sm"
      icon={icon}
      iconTone={tone}
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={loading}>{cancelLabel}</Button>
          <Button
            variant={tone === 'danger' ? 'dangerSolid' : 'primary'}
            onClick={submit}
            loading={loading}
            disabled={blocked}
          >
            {confirmLabel}
          </Button>
        </>
      }
    >
      <p className="text-[13px] leading-relaxed" style={{ color: 'var(--text-secondary)' }}>
        {message}
      </p>
      {confirmText && (
        <form
          className="mt-4"
          onSubmit={(e) => { e.preventDefault(); submit() }}
        >
          <label htmlFor={inputId} className="ui-label">
            Type <span className="font-mono" style={{ color: 'var(--text-primary)' }}>{confirmText}</span> to confirm
          </label>
          <input
            id={inputId}
            className="ui-input font-mono mt-1.5"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            autoComplete="off"
            spellCheck={false}
            disabled={loading}
          />
        </form>
      )}
    </Modal>
  )
}

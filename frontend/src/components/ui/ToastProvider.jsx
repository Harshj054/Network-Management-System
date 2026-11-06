import { createContext, useCallback, useContext, useMemo, useRef, useState } from 'react'
import { CheckCircle2, AlertTriangle, XCircle, Info, X } from 'lucide-react'

const ToastContext = createContext(null)

const ICONS = {
  success: CheckCircle2,
  error: XCircle,
  warning: AlertTriangle,
  info: Info,
}

const TONE_COLOR = {
  success: 'var(--success)',
  error: 'var(--danger)',
  warning: 'var(--warning)',
  info: 'var(--accent)',
}

/**
 * Application-wide notifications.
 *
 * Replaces blocking `alert()` calls with a quiet, dismissible corner stack —
 * confirmation without interrupting the operator's task.
 */
export function ToastProvider({ children }) {
  const [toasts, setToasts] = useState([])
  const seq = useRef(0)

  const dismiss = useCallback((id) => {
    setToasts((list) => list.filter((t) => t.id !== id))
  }, [])

  const push = useCallback((tone, title, description, duration = 4500) => {
    const id = ++seq.current
    setToasts((list) => [...list.slice(-3), { id, tone, title, description }])
    if (duration > 0) setTimeout(() => dismiss(id), duration)
    return id
  }, [dismiss])

  const api = useMemo(() => ({
    success: (title, description) => push('success', title, description),
    error: (title, description) => push('error', title, description, 6000),
    warning: (title, description) => push('warning', title, description, 5500),
    info: (title, description) => push('info', title, description),
    dismiss,
  }), [push, dismiss])

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="ui-toast-region" role="region" aria-label="Notifications">
        {toasts.map((t) => {
          const Icon = ICONS[t.tone] || Info
          return (
            <div
              key={t.id}
              className={`ui-toast is-${t.tone}`}
              role={t.tone === 'error' ? 'alert' : 'status'}
              aria-live={t.tone === 'error' ? 'assertive' : 'polite'}
            >
              <Icon
                size={15}
                className="shrink-0 mt-px"
                style={{ color: TONE_COLOR[t.tone] }}
                aria-hidden="true"
              />
              <div className="min-w-0 flex-1">
                <p className="ui-toast-title">{t.title}</p>
                {t.description && <p className="ui-toast-desc">{t.description}</p>}
              </div>
              <button
                type="button"
                className="ui-icon-btn ui-icon-btn-sm shrink-0"
                onClick={() => dismiss(t.id)}
                aria-label="Dismiss notification"
              >
                <X size={13} />
              </button>
            </div>
          )
        })}
      </div>
    </ToastContext.Provider>
  )
}

/**
 * Returns the toast API. Safe to call outside a provider — it degrades to a
 * no-op rather than throwing, so a component can never crash a page over a
 * notification.
 */
export function useToast() {
  return useContext(ToastContext) || {
    success: () => {}, error: () => {}, warning: () => {}, info: () => {}, dismiss: () => {},
  }
}

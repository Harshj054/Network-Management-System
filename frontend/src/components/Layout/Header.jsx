import { useNavigate } from 'react-router-dom'
import { Search, Bell, LogOut, X, AlertTriangle } from 'lucide-react'
import { useAuth } from '../../context/AuthContext'
import { useRealtime } from '../../context/RealtimeContext'
import CommandPalette from '../ui/CommandPalette'
import useCommandPalette from '../ui/useCommandPalette'

export default function Header() {
  const { user, logout } = useAuth()
  const { alerts, alertBanner, dismissBanner } = useRealtime()
  const navigate = useNavigate()
  const unread = alerts.length
  const [paletteOpen, setPaletteOpen] = useCommandPalette()

  const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || '')

  return (
    <>
      {alertBanner && (
        <div
          className="flex items-center justify-between gap-3 px-5 py-2 anim-fade-in"
          style={{
            background: alertBanner.severity === 'critical' ? 'var(--danger-dim)' : 'var(--warning-dim)',
            color: alertBanner.severity === 'critical' ? 'var(--danger)' : 'var(--warning)',
            borderBottom: '1px solid var(--border)',
          }}
          role="alert"
        >
          <span className="flex items-center gap-2 min-w-0 text-[12.5px] font-medium">
            <AlertTriangle size={14} className="shrink-0" aria-hidden="true" />
            <span
              className="ui-badge"
              style={{ color: 'inherit', background: 'transparent', border: '1px solid currentColor' }}
            >
              {alertBanner.severity}
            </span>
            <span className="truncate">{alertBanner.message}</span>
          </span>
          <button
            onClick={dismissBanner}
            className="ui-icon-btn ui-icon-btn-sm shrink-0"
            aria-label="Dismiss alert"
          >
            <X size={14} />
          </button>
        </div>
      )}

      <header
        className="flex items-center justify-between gap-4 px-5 shrink-0 sticky top-0 z-20"
        style={{
          height: 52,
          /* Was var(--header-bg), which is not defined in this stylesheet — the
             bar had no background of its own and inherited the page. */
          background: 'var(--bg-surface)',
          borderBottom: '1px solid var(--border)',
        }}
      >
        {/*
          Opens the command palette rather than being a text field of its own —
          one search surface, reachable by click or by Ctrl/Cmd+K.
        */}
        <button
          type="button"
          onClick={() => setPaletteOpen(true)}
          className="ui-header-search hidden md:flex"
          aria-label="Search assets and pages"
          aria-haspopup="dialog"
        >
          <Search size={14} aria-hidden="true" />
          <span>Search assets and pages…</span>
          <kbd className="ui-kbd">{isMac ? '⌘' : 'Ctrl'} K</kbd>
        </button>
        <button
          type="button"
          onClick={() => setPaletteOpen(true)}
          className="ui-icon-btn md:hidden"
          aria-label="Search assets and pages"
        >
          <Search size={16} />
        </button>

        <div className="flex items-center gap-2 shrink-0">
          <button
            onClick={() => navigate('/alerts')}
            className="ui-icon-btn relative"
            aria-label={unread > 0 ? `${unread} unread alerts` : 'Alerts'}
            title="Alerts"
          >
            <Bell size={16} />
            {unread > 0 && (
              <span
                className="absolute ui-num flex items-center justify-center"
                style={{
                  top: 3, right: 3,
                  minWidth: 15, height: 15, padding: '0 3px',
                  borderRadius: 'var(--r-pill)',
                  background: 'var(--danger)',
                  color: 'var(--on-danger)',
                  fontSize: 9,
                  fontWeight: 700,
                }}
              >
                {unread > 99 ? '99+' : unread}
              </span>
            )}
          </button>

          <div aria-hidden="true" style={{ width: 1, height: 22, background: 'var(--border)' }} />

          <div className="flex items-center gap-2.5">
            <div className="text-right hidden sm:block">
              <p className="text-[12.5px] font-semibold leading-tight" style={{ color: 'var(--text-primary)' }}>
                {user?.username || '—'}
              </p>
              <p className="text-[9.5px] uppercase tracking-wider" style={{ color: 'var(--text-muted)' }}>
                {user?.role || 'user'}
              </p>
            </div>
            <button
              onClick={logout}
              className="ui-icon-btn ui-icon-btn-danger"
              title="Sign out"
              aria-label="Sign out"
            >
              <LogOut size={16} />
            </button>
          </div>
        </div>

        <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />
      </header>
    </>
  )
}

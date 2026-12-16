import { useEffect, useState } from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import {
  Server, KeyRound, Network, Radar, Bell, ScrollText, Binary,
  Sun, Moon, LogOut, AlertTriangle, X, PanelLeftClose, PanelLeftOpen, ShieldCheck,
  Layers, Users, Timer, Activity, Gauge, Wrench, Target, Inbox, UsersRound, BellRing,
  Waypoints, CalendarClock, LayoutGrid, TrendingUp, Volume2, FileText,
} from 'lucide-react'
import api from '../../api'
import { useTheme } from '../../context/ThemeContext'
import { useAuth } from '../../context/AuthContext'
import { useRealtime } from '../../context/RealtimeContext'
import CommandPalette from '../ui/CommandPalette'
import AlertSoundsModal from '../notifications/AlertSounds'
import { hiddenFromUser, isAuditor, reportAccess } from '../../utils/access'
import useCommandPalette from '../ui/useCommandPalette'
import { PRODUCT_NAME, ProductMark, ProductWordmark } from './BrandFooter'
import { severityMeta } from '../ui/severity'

/**
 * Navigation is grouped by operator intent rather than listed flat, so the
 * console reads as a product with distinct domains. Every existing route is
 * preserved exactly as it was.
 */
const NAV_SECTIONS = [
  {
    label: 'Overview',
    items: [
      // The Operations overview ("/") is the default predefined dashboard.
      { name: 'Dashboards', icon: LayoutGrid, to: '/dashboards', alsoActive: ['/'] },
      { name: 'KPIs', icon: TrendingUp, to: '/kpis' },
    ],
  },
  {
    label: 'Network',
    items: [
      { name: 'Inventory', icon: Server, to: '/inventory' },
      { name: 'Discovery', icon: Radar, to: '/discovery', estateWide: true },
      { name: 'Topology', icon: Network, to: '/topology' },
      { name: 'Traffic', icon: Activity, to: '/traffic' },
      { name: 'WAN QoS', icon: Waypoints, to: '/wan-qos' },
      { name: 'Lifecycle', icon: CalendarClock, to: '/lifecycle' },
      { name: 'MIB Browser', icon: Binary, to: '/mib' },
    ],
  },
  {
    label: 'Organisation',
    items: [
      { name: 'Groups', icon: Layers, to: '/groups', adminOnly: true },
      { name: 'Accounts', icon: Users, to: '/accounts', adminOnly: true },
      // Polling settings and the pollers (formerly a separate Pollers entry).
      { name: 'Polling', icon: Timer, to: '/polling', roles: ['admin', 'operator', 'auditor'] },
    ],
  },
  {
    label: 'Access',
    items: [{ name: 'Credentials', icon: KeyRound, to: '/credentials' }],
  },
  {
    label: 'Operations',
    items: [
      { name: 'Alerts', icon: Bell, to: '/alerts', badge: 'alerts' },
      // Static thresholds, dynamic (sigma) thresholds and rules in one place.
      { name: 'Thresholds & rules', icon: Gauge, to: '/thresholds' },
      { name: 'Logs', icon: ScrollText, to: '/logs' },
      { name: 'Maintenance', icon: Wrench, to: '/maintenance' },
      { name: 'SLA', icon: Target, to: '/sla' },
      { name: 'Event sources', icon: Inbox, to: '/event-sources', adminOnly: true },
      { name: 'Alarm workflow', icon: UsersRound, to: '/workflow', adminOnly: true },
      // Everyone's own alert sounds are in the account menu (sidebar footer).
      { name: 'Notifications', icon: BellRing, to: '/notifications', adminOnly: true },
    ],
  },
  {
    // Its own section rather than an item under Operations: the audit is not
    // an operational tool, and an operator should not reach for it in the
    // same motion as the alert list.
    label: 'Governance',
    items: [
      { name: 'Audit', icon: ShieldCheck, to: '/audit', estateWide: true, auditorKeeps: true },
      // On-demand reports (formerly Audit → Reports) and scheduled reports.
      { name: 'Reports', icon: FileText, to: '/reports', show: (u) => { const r = reportAccess(u); return r.reports || r.schedules } },
    ],
  },
]

const ICON = 17

/* How often the rail re-reads the open-alert count. The poller writes every
   30s, so anything faster shows the same number; /dashboard/pulse is
   index-only counts, which is what makes polling it from every page
   affordable. */
const PULSE_MS = 30_000

export default function Sidebar({ expanded, pinned, onTogglePin, onHoverChange, canPin }) {
  const { theme, toggle } = useTheme()
  const { user, logout } = useAuth()
  const { alerts, alertBanner, dismissBanner } = useRealtime()
  const [paletteOpen, setPaletteOpen] = useCommandPalette()
  const [pulse, setPulse] = useState(null)
  const [soundsOpen, setSoundsOpen] = useState(false)
  const navigate = useNavigate()
  const { pathname } = useLocation()
  // An item can also light up on routes it absorbed (Dashboards on "/").
  const lit = (item, isActive) => isActive || Boolean(item.alsoActive?.includes(pathname))

  /* adminOnly: the page is for administrators. estateWide: the page covers every
     device, so an account limited to its groups has no use for it. auditorKeeps:
     except an auditor, for whom the API limits it to that account's devices. */
  const sections = NAV_SECTIONS
    .map((section) => ({
      ...section,
      items: section.items.filter((item) => (
        (!item.adminOnly || user?.role === 'admin')
        && (!item.roles || item.roles.includes(user?.role))
        && (!item.estateWide || !user?.restricted || (item.auditorKeeps && isAuditor(user)))
        && !hiddenFromUser(user, item.to)
        && (!item.show || item.show(user))
      )),
    }))
    .filter((section) => section.items.length > 0)

  /* The websocket only carries alerts that fired since this tab opened, so
     on a fresh load the badge reads zero against an estate with 40 open.
     The server count is the floor; the live feed can only raise it. */
  const unread = Math.max(alerts.length, pulse?.alerts ?? 0)
  /* Without the Alerts page, the count and the banner have nowhere to lead. */
  const seesAlerts = !hiddenFromUser(user, '/alerts')

  useEffect(() => {
    if (!seesAlerts) return undefined
    let cancelled = false
    const read = () => api.get('/dashboard/pulse')
      .then((r) => {
        if (cancelled) return
        setPulse(r.data)
      })
      .catch(() => { /* the rail still navigates without it */ })
    read()
    const id = setInterval(read, PULSE_MS)
    return () => { cancelled = true; clearInterval(id) }
  }, [seesAlerts])

  const rowStyle = {
    padding: expanded ? '0 10px' : 0,
    justifyContent: expanded ? 'flex-start' : 'center',
    gap: expanded ? 10 : 0,
  }

  return (
    <>
      {/* Realtime alert banner */}
      {alertBanner && seesAlerts && (
        <div
          role="alert"
          className="fixed top-0 left-0 right-0 z-50 flex items-center justify-between gap-3 px-5 anim-fade-in"
          style={{
            height: 36,
            background: 'var(--bg-elevated)',
            borderBottom: `1px solid ${severityMeta(alertBanner.severity).bar}`,
            boxShadow: 'var(--elev-2)',
          }}
        >
          <span className="flex items-center gap-2.5 min-w-0">
            <AlertTriangle
              size={14}
              className="shrink-0"
              style={{ color: severityMeta(alertBanner.severity).bar }}
            />
            <span
              className="ui-badge"
              style={{
                background: severityMeta(alertBanner.severity).bg,
                color: severityMeta(alertBanner.severity).bar,
              }}
            >
              {alertBanner.severity}
            </span>
            <span className="text-[12.5px] truncate" style={{ color: 'var(--text-primary)' }}>
              {alertBanner.message}
            </span>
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

      {/* Scrim while the rail is hover-expanded over content */}
      <div
        aria-hidden="true"
        className="fixed inset-0 z-30 transition-opacity pointer-events-none"
        style={{
          background: 'rgba(0,0,0,0.28)',
          opacity: expanded && !pinned ? 1 : 0,
          transitionDuration: 'var(--dur)',
        }}
      />

      <aside
        aria-label="Main navigation"
        onMouseEnter={() => onHoverChange?.(true)}
        onMouseLeave={() => onHoverChange?.(false)}
        onFocus={() => onHoverChange?.(true)}
        onBlur={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget)) onHoverChange?.(false)
        }}
        className="fixed left-3 top-3 bottom-3 z-40 flex flex-col overflow-hidden"
        style={{
          width: expanded ? 'var(--rail-w-open)' : 'var(--rail-w)',
          background: 'var(--sidebar-bg)',
          backdropFilter: 'blur(20px)',
          WebkitBackdropFilter: 'blur(20px)',
          border: '1px solid var(--border)',
          borderRadius: 'var(--r-xl)',
          boxShadow: expanded && !pinned ? 'var(--elev-3)' : 'var(--elev-1)',
          transition: 'width var(--dur) var(--ease), box-shadow var(--dur) var(--ease)',
        }}
      >
        {/* Brand */}
        <div
          className="flex items-center shrink-0"
          style={{
            height: 52,
            padding: expanded ? '0 12px' : 0,
            justifyContent: expanded ? 'flex-start' : 'center',
            borderBottom: '1px solid var(--border)',
          }}
        >
          <button
            type="button"
            onClick={onTogglePin}
            className="flex items-center justify-center shrink-0"
            style={{
              width: 28, height: 28,
              borderRadius: 'var(--r-md)',
              background: 'transparent',
              border: 0,
              cursor: canPin ? 'pointer' : 'default',
            }}
            aria-label={pinned ? 'Collapse navigation' : 'Expand navigation'}
            title={PRODUCT_NAME}
          >
            <ProductMark height={24} />
          </button>

          <div
            className="overflow-hidden min-w-0"
            style={{
              width: expanded ? 128 : 0,
              opacity: expanded ? 1 : 0,
              marginLeft: expanded ? 9 : 0,
              transition: 'width var(--dur) var(--ease), opacity var(--dur) var(--ease)',
            }}
          >
            <ProductWordmark height={15} className="block" />
            <p className="text-[9.5px] whitespace-nowrap mt-0.5" style={{ color: 'var(--text-muted)' }}>
              Network Operations
            </p>
          </div>

          {expanded && canPin && (
            <button
              type="button"
              onClick={onTogglePin}
              className="ui-icon-btn ui-icon-btn-sm shrink-0 ml-auto"
              aria-label={pinned ? 'Unpin navigation' : 'Pin navigation open'}
              title={pinned ? 'Unpin navigation' : 'Pin navigation open'}
            >
              {pinned ? <PanelLeftClose size={14} /> : <PanelLeftOpen size={14} />}
            </button>
          )}
        </div>

        {/* Navigation */}
        <nav className="flex-1 overflow-y-auto overflow-x-hidden py-2.5 px-2">
          {sections.map((section, si) => (
            <div key={section.label} className={si > 0 ? 'mt-3.5' : ''}>
              {expanded ? (
                <p className="ui-eyebrow px-2.5 pb-1.5 whitespace-nowrap anim-fade-in">
                  {section.label}
                </p>
              ) : (
                si > 0 && (
                  <div
                    aria-hidden="true"
                    className="mx-3 mb-2.5"
                    style={{ height: 1, background: 'var(--border)' }}
                  />
                )
              )}

              <div className="space-y-0.5">
                {section.items.map((item) => (
                  <NavLink
                    key={item.name}
                    to={item.to}
                    end={item.to === '/'}
                    className="nav-item group relative flex items-center text-[12.5px] font-medium"
                    style={({ isActive: navActive }) => { const isActive = lit(item, navActive); return ({
                      height: 34,
                      borderRadius: 'var(--r-md)',
                      background: isActive ? 'var(--sidebar-active)' : 'transparent',
                      color: isActive ? 'var(--accent)' : 'var(--text-secondary)',
                      ...rowStyle,
                    }) }}
                  >
                    {({ isActive: navActive }) => { const isActive = lit(item, navActive); return (
                      <>
                        {/* Inside the row, not at the rail's edge: the
                            marker used to sit outside the pill's rounded
                            background and read as a separate element. */}
                        {isActive && (
                          <span
                            aria-hidden="true"
                            className="absolute top-1/2 -translate-y-1/2"
                            style={{
                              left: expanded ? 3 : '50%',
                              marginLeft: expanded ? 0 : -13,
                              width: 3, height: expanded ? 15 : 20,
                              borderRadius: 2,
                              background: 'var(--accent)',
                              transition: 'height var(--dur) var(--ease)',
                            }}
                          />
                        )}
                        <item.icon size={ICON} strokeWidth={isActive ? 2.1 : 1.8} className="shrink-0" aria-hidden="true" />
                        <span
                          className="whitespace-nowrap overflow-hidden text-left"
                          style={{
                            width: expanded ? 118 : 0,
                            opacity: expanded ? 1 : 0,
                            transition: 'width var(--dur) var(--ease), opacity var(--dur) var(--ease)',
                          }}
                        >
                          {item.name}
                        </span>
                        {item.badge === 'alerts' && unread > 0 && (
                          <span
                            className="absolute flex items-center justify-center ui-num"
                            style={{
                              minWidth: 16, height: 16, padding: '0 4px',
                              borderRadius: 'var(--r-pill)',
                              background: 'var(--danger)',
                              color: 'var(--on-danger)',
                              fontSize: 9,
                              fontWeight: 700,
                              top: expanded ? 9 : 4,
                              right: expanded ? 8 : 6,
                            }}
                            aria-label={`${unread} unread alerts`}
                          >
                            {unread > 99 ? '99+' : unread}
                          </span>
                        )}
                      </>
                    ) }}
                  </NavLink>
                ))}
              </div>
            </div>
          ))}
        </nav>

        {/* Utilities + identity */}
        <div className="shrink-0 px-2 pb-2.5 pt-2" style={{ borderTop: '1px solid var(--border)' }}>
          <button
            onClick={toggle}
            title={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            className="nav-item group relative flex items-center w-full text-[12.5px] font-medium"
            style={{
              height: 34,
              borderRadius: 'var(--r-md)',
              color: 'var(--text-secondary)',
              background: 'transparent',
              border: 0,
              cursor: 'pointer',
              ...rowStyle,
            }}
          >
            {theme === 'dark'
              ? <Sun size={ICON} strokeWidth={1.8} className="shrink-0" aria-hidden="true" />
              : <Moon size={ICON} strokeWidth={1.8} className="shrink-0" aria-hidden="true" />}
            <span
              className="whitespace-nowrap overflow-hidden text-left"
              style={{
                width: expanded ? 118 : 0,
                opacity: expanded ? 1 : 0,
                transition: 'width var(--dur) var(--ease), opacity var(--dur) var(--ease)',
              }}
            >
              {theme === 'dark' ? 'Light theme' : 'Dark theme'}
            </span>
          </button>

          <div
            className="flex items-center mt-1"
            style={{ height: 40, ...rowStyle }}
          >
            <span
              className="flex items-center justify-center shrink-0 text-[11px] font-bold"
              style={{
                width: 28, height: 28,
                borderRadius: 'var(--r-md)',
                background: 'var(--accent-solid)',
                color: 'var(--on-accent)',
              }}
              aria-hidden="true"
            >
              {user?.username?.[0]?.toUpperCase() || '?'}
            </span>
            <div
              className="overflow-hidden min-w-0"
              style={{
                width: expanded ? 68 : 0,
                opacity: expanded ? 1 : 0,
                transition: 'width var(--dur) var(--ease), opacity var(--dur) var(--ease)',
              }}
            >
              <p
                className="text-[12px] font-semibold truncate leading-tight"
                style={{ color: 'var(--text-primary)' }}
              >
                {user?.username || '—'}
              </p>
              <p
                className="text-[9.5px] uppercase tracking-wider truncate"
                style={{ color: 'var(--text-muted)' }}
              >
                {user?.role || 'user'}
              </p>
            </div>
            <button
              onClick={() => setSoundsOpen(true)}
              title="My alert sounds"
              aria-label="My alert sounds"
              className="ui-icon-btn ui-icon-btn-sm shrink-0"
              style={{
                width: expanded ? 28 : 0,
                opacity: expanded ? 1 : 0,
                marginLeft: expanded ? 'auto' : 0,
                pointerEvents: expanded ? 'auto' : 'none',
                transition: 'width var(--dur) var(--ease), opacity var(--dur) var(--ease)',
              }}
            >
              <Volume2 size={14} />
            </button>
            <button
              onClick={() => navigate('/change-password')}
              title="Change password"
              aria-label="Change password"
              className="ui-icon-btn ui-icon-btn-sm shrink-0"
              style={{
                width: expanded ? 28 : 0,
                opacity: expanded ? 1 : 0,
                pointerEvents: expanded ? 'auto' : 'none',
                transition: 'width var(--dur) var(--ease), opacity var(--dur) var(--ease)',
              }}
            >
              <KeyRound size={14} />
            </button>
            <button
              onClick={logout}
              title="Sign out"
              aria-label="Sign out"
              className="ui-icon-btn ui-icon-btn-sm ui-icon-btn-danger shrink-0"
              style={{
                width: expanded ? 28 : 0,
                opacity: expanded ? 1 : 0,
                pointerEvents: expanded ? 'auto' : 'none',
                transition: 'width var(--dur) var(--ease), opacity var(--dur) var(--ease)',
              }}
            >
              <LogOut size={14} />
            </button>
          </div>
        </div>
      </aside>

      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} />
      <AlertSoundsModal open={soundsOpen} onClose={() => setSoundsOpen(false)} />
    </>
  )
}

import { useAuth } from '../../context/AuthContext'
import { hiddenFromUser, isAuditor } from '../../utils/access'
import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate } from 'react-router-dom'
import {
  Search, CornerDownLeft, ArrowUp, ArrowDown, Server, LayoutDashboard, Boxes,
  KeyRound, Radar, Share2, Bell, ScrollText, ShieldCheck, Users } from 'lucide-react'
import api from '../../api'

/**
 * CommandPalette — global keyboard-driven navigation and asset lookup.
 *
 * Opens on Ctrl/Cmd+K from anywhere, or from the header search field. It searches
 * two real sources only: the static route table below and the live /devices
 * response.
 * There is no fabricated result set — if the device list is empty, the asset
 * group simply does not appear.
 *
 * The device list is fetched once per open and cached for the lifetime of the
 * palette so typing does not issue a request per keystroke.
 */

const NAV_ITEMS = [
  { id: 'nav-dashboard',  label: 'Dashboard',   to: '/',            icon: LayoutDashboard, keywords: 'overview home metrics poller' },
  { id: 'nav-inventory',  label: 'Inventory',   to: '/inventory',   icon: Boxes,           keywords: 'assets devices hosts nodes' },
  { id: 'nav-discovery',  label: 'Discovery',   to: '/discovery',   icon: Radar,           keywords: 'scan subnet sweep snmp find' },
  { id: 'nav-topology',   label: 'Topology',    to: '/topology',    icon: Share2,          keywords: 'map graph network diagram links' },
  { id: 'nav-creds',      label: 'Credentials', to: '/credentials', icon: KeyRound,        keywords: 'secrets vault ssh keys accounts' },
  { id: 'nav-alerts',     label: 'Alerts',      to: '/alerts',      icon: Bell,            keywords: 'notifications rules thresholds incidents' },
  { id: 'nav-logs',       label: 'System Logs', to: '/logs',        icon: ScrollText,      keywords: 'syslog messages events severity' },
  { id: 'nav-groups',     label: 'Groups',      to: '/groups',      icon: Boxes,           keywords: 'groups subnets scopes access grants', adminOnly: true },
  { id: 'nav-accounts',   label: 'Accounts',    to: '/accounts',    icon: Users,           keywords: 'users accounts roles permissions grants', adminOnly: true },
  { id: 'nav-audit',      label: 'Audit',       to: '/audit',       icon: ShieldCheck,     keywords: 'audit records devices history', auditorOnly: true },
].map((i) => ({ ...i, group: 'Pages' }))

/** Case-insensitive subsequence-free scoring: prefix > word start > substring. */
function score(haystack, needle) {
  if (!needle) return 0
  const h = haystack.toLowerCase()
  const n = needle.toLowerCase()
  const idx = h.indexOf(n)
  if (idx === -1) return -1
  if (idx === 0) return 3
  if (h[idx - 1] === ' ' || h[idx - 1] === '-' || h[idx - 1] === '.') return 2
  return 1
}

export default function CommandPalette({ open, onClose }) {
  // The panel is remounted per open, so its initial state is always correct and
  // no reset-on-open effect is needed.
  if (!open) return null
  return <CommandPalettePanel onClose={onClose} />
}

function CommandPalettePanel({ onClose }) {
  const navigate = useNavigate()
  const { user } = useAuth()
  const navItems = useMemo(() => NAV_ITEMS.filter((i) => (
    !hiddenFromUser(user, i.to) && (!i.auditorOnly || isAuditor(user)) &&
    (!i.adminOnly || user?.role === 'admin')
  )), [user])
  const [query, setQuery] = useState('')
  const [devices, setDevices] = useState([])
  const [activeIdx, setActiveIdx] = useState(0)
  const inputRef = useRef(null)
  const listRef = useRef(null)
  const restoreFocusRef = useRef(null)

  // Fetch the asset list once per open. A failure is silent — the palette still
  // works for navigation, which is the more common use.
  useEffect(() => {
    let cancelled = false
    api.get('/devices')
      .then((r) => { if (!cancelled) setDevices(Array.isArray(r.data) ? r.data : []) })
      .catch(() => { if (!cancelled) setDevices([]) })
    return () => { cancelled = true }
  }, [])

  // Focus the field on mount, lock background scroll, and hand focus back to
  // whatever opened the palette when it closes.
  useEffect(() => {
    const trigger = document.activeElement
    restoreFocusRef.current = trigger
    const t = setTimeout(() => inputRef.current?.focus(), 0)
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      clearTimeout(t)
      document.body.style.overflow = prevOverflow
      restoreFocusRef.current?.focus?.()
    }
  }, [])

  const results = useMemo(() => {
    const q = query.trim()

    const navMatches = navItems
      .map((item) => {
        const s = q ? Math.max(score(item.label, q), score(item.keywords, q) > 0 ? 1 : -1) : 1
        return s < 0 ? null : { ...item, _score: s }
      })
      .filter(Boolean)

    const deviceMatches = q
      ? devices
          .map((d) => {
            const name = d.display_name || d.hostname || d.name || ''
            const ip = d.ip_address || ''
            const s = Math.max(score(name, q), score(ip, q))
            if (s < 0) return null
            return {
              id: `dev-${d.id}`,
              label: name || ip || `Asset ${d.id}`,
              meta: name && ip ? ip : (d.device_type || d.vendor || ''),
              group: 'Assets',
              to: `/inventory/${d.id}`,
              icon: Server,
              status: d.status,
              _score: s,
            }
          })
          .filter(Boolean)
      : []

    const sortByScore = (a, b) => b._score - a._score || a.label.localeCompare(b.label)
    // Assets lead when the query looks like an address or matches an asset exactly.
    const assets = deviceMatches.sort(sortByScore).slice(0, 8)
    const nav = navMatches.sort(sortByScore).slice(0, q ? 6 : navItems.length)

    const assetsFirst = assets.length > 0 && assets[0]._score >= 2 && (nav[0]?._score ?? 0) < 3
    return assetsFirst ? [...assets, ...nav] : [...nav, ...assets]
  }, [navItems, query, devices])

  const run = useCallback((item) => {
    if (!item) return
    onClose()
    navigate(item.to)
  }, [navigate, onClose])

  const onKeyDown = (e) => {
    if (e.key === 'Escape') { e.preventDefault(); onClose(); return }
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActiveIdx((i) => (results.length ? (i + 1) % results.length : 0))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setActiveIdx((i) => (results.length ? (i - 1 + results.length) % results.length : 0))
    } else if (e.key === 'Enter') {
      e.preventDefault()
      run(results[activeIdx])
    }
  }

  // Keep the highlighted row inside the scroll viewport.
  useEffect(() => {
    const node = listRef.current?.querySelector('[data-active="true"]')
    node?.scrollIntoView({ block: 'nearest' })
  }, [activeIdx])

  let lastGroup = null

  return createPortal(
    <div
      className="ui-cmdk-backdrop"
      onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}
    >
      <div
        className="ui-cmdk"
        role="dialog"
        aria-modal="true"
        aria-label="Search and navigate"
        onKeyDown={onKeyDown}
      >
        <div className="ui-cmdk-input">
          <Search size={16} aria-hidden="true" />
          <input
            ref={inputRef}
            type="text"
            value={query}
            onChange={(e) => { setQuery(e.target.value); setActiveIdx(0) }}
            placeholder="Search assets and pages…"
            aria-label="Search assets and pages"
            aria-autocomplete="list"
            aria-controls="cmdk-results"
            aria-activedescendant={results[activeIdx]?.id}
            autoComplete="off"
            spellCheck="false"
          />
          <kbd className="ui-kbd">Esc</kbd>
        </div>

        <div className="ui-cmdk-list" ref={listRef} id="cmdk-results" role="listbox">
          {results.length === 0 && (
            <p className="ui-cmdk-empty">
              No assets or pages match “{query}”.
            </p>
          )}
          {results.map((item, i) => {
            const showGroup = item.group !== lastGroup
            lastGroup = item.group
            const Icon = item.icon
            return (
              <div key={item.id}>
                {showGroup && <div className="ui-cmdk-group">{item.group}</div>}
                <div
                  id={item.id}
                  role="option"
                  aria-selected={i === activeIdx}
                  data-active={i === activeIdx}
                  className="ui-cmdk-item"
                  onMouseMove={() => setActiveIdx(i)}
                  onClick={() => run(item)}
                >
                  <Icon size={14} aria-hidden="true" />
                  <span className="ui-cmdk-label">{item.label}</span>
                  {item.meta && <span className="ui-cmdk-meta font-mono">{item.meta}</span>}
                  {item.status && (
                    <span
                      className="ui-cmdk-dot"
                      style={{
                        background: item.status === 'up' || item.status === 'online'
                          ? 'var(--success)'
                          : item.status === 'down' || item.status === 'offline'
                            ? 'var(--danger)'
                            : 'var(--text-muted)',
                      }}
                      aria-hidden="true"
                    />
                  )}
                  <CornerDownLeft className="ui-cmdk-enter" size={12} aria-hidden="true" />
                </div>
              </div>
            )
          })}
        </div>

        <div className="ui-cmdk-footer">
          <span><ArrowUp size={10} aria-hidden="true" /><ArrowDown size={10} aria-hidden="true" /> navigate</span>
          <span><CornerDownLeft size={10} aria-hidden="true" /> open</span>
          <span className="ml-auto">
            {devices.length > 0 ? `${devices.length} asset${devices.length === 1 ? '' : 's'} indexed` : 'Pages only'}
          </span>
        </div>
      </div>
    </div>,
    document.body,
  )
}

import { useCallback, useEffect, useState } from 'react'
import Sidebar from './Sidebar'
import BrandFooter from './BrandFooter'
import NotificationCenter from '../notifications/NotificationCenter'

const PIN_KEY = 'nms_sidebar_pinned'

/**
 * Application shell.
 *
 * Owns the sidebar's pinned state so the content area can reserve the right
 * amount of room, and applies the standard page gutter and max width — pages
 * themselves only render their own content.
 */
export default function MainLayout({ children }) {
  const [pinned, setPinned] = useState(() => localStorage.getItem(PIN_KEY) === 'true')
  const [hovered, setHovered] = useState(false)
  const [compact, setCompact] = useState(() => window.innerWidth < 1024)

  useEffect(() => {
    const onResize = () => setCompact(window.innerWidth < 1024)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  const togglePinned = useCallback(() => {
    setPinned((p) => {
      localStorage.setItem(PIN_KEY, String(!p))
      return !p
    })
  }, [])

  // Pinning is a deliberate choice on wide screens only; below 1024px the rail
  // stays collapsed so the content keeps its width.
  const isPinned = pinned && !compact
  const expanded = isPinned || hovered
  const gutter = isPinned ? 'var(--rail-w-open)' : 'var(--rail-w)'

  // The shell is exactly one viewport tall and never scrolls itself. That is
  // what lets a page hand a *definite* height down to its content: a flex child
  // can only be told "fill the leftover space" if something above it knows how
  // much space there is. With min-height the chain has no upper bound, so a
  // 1024-row table just grows the document to 45,000px and the window scrollbar
  // takes over instead of the table's own.
  return (
    <div className="h-screen overflow-hidden" style={{ background: 'var(--gradient-bg)' }}>
      <Sidebar
        expanded={expanded}
        pinned={isPinned}
        onTogglePin={togglePinned}
        onHoverChange={setHovered}
        canPin={!compact}
      />
      <main
        id="main-content"
        className="h-screen flex flex-col overflow-hidden"
        style={{
          marginLeft: `calc(${gutter} + 12px)`,
          // No bottom padding: the footer closes the column instead.
          padding: 'var(--sp-6) var(--sp-6) 0',
          transition: 'margin-left var(--dur) var(--ease)',
        }}
      >
        {/* Pages that simply flow (Dashboard, Device detail) scroll here, which
            looks identical to a window scroll. Pages that opt into `fill` sit
            exactly inside it and scroll within their own card instead. */}
        <div className="ui-page flex-1 min-h-0 flex flex-col overflow-y-auto overflow-x-hidden">
          {children}
        </div>
        <BrandFooter variant="shell" />
      </main>
      {/* Pop-up and audio alerts for this user (Task 5.1). */}
      <NotificationCenter />
    </div>
  )
}

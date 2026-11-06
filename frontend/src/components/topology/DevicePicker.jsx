import { deviceName } from '../../utils/device'
import { useState, useMemo, useRef, useEffect, useCallback } from 'react'
import { Search, CornerDownLeft } from 'lucide-react'
import { DEVICE_ICONS, deviceIconKey } from '../inventory/deviceIcon'
import { deviceTypeLabel } from './deviceTypes'

/**
 * Search a device by IP or hostname and place it on the canvas.
 *
 * There is no combobox primitive in the UI kit, so this composes the existing
 * `ui-cmdk-*` classes — the same visual language as the command palette, which
 * is the other place in the app where you type to find a device.
 *
 * Devices already on the canvas are not hidden. They stay in the list, marked,
 * and selecting one pans to the node instead of placing a duplicate. Hiding
 * them would leave a user typing an IP they know exists and seeing nothing.
 */

/** Matches CommandPalette's ranking so the two search surfaces agree. */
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

const MAX_RESULTS = 8

export default function DevicePicker({ devices, placedDeviceIds, onPlace, onReveal, disabled }) {
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const [open, setOpen] = useState(false)
  const wrapRef = useRef(null)
  const inputRef = useRef(null)

  const results = useMemo(() => {
    const q = query.trim()
    if (!q) return []
    return devices
      .map((d) => {
        const s = Math.max(score(d.display_name || '', q), score(d.display_name || '', q), score(d.hostname || '', q), score(d.ip_address || '', q))
        return s < 0 ? null : { device: d, _score: s }
      })
      .filter(Boolean)
      .sort((a, b) => b._score - a._score || a.device.ip_address.localeCompare(b.device.ip_address))
      .slice(0, MAX_RESULTS)
  }, [devices, query])

  // Close on outside click — the list is inline, not a portal, so this is the
  // only dismissal path besides Escape.
  useEffect(() => {
    if (!open) return undefined
    const onDown = (e) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target)) setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open])

  const choose = useCallback((entry) => {
    if (!entry) return
    const { device } = entry
    if (placedDeviceIds.has(device.id)) onReveal(device.id)
    else onPlace(device)
    setQuery('')
    setOpen(false)
  }, [placedDeviceIds, onPlace, onReveal])

  const onKeyDown = (e) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActive((i) => Math.min(i + 1, results.length - 1))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setActive((i) => Math.max(i - 1, 0))
    } else if (e.key === 'Enter') {
      e.preventDefault()
      choose(results[activeIndex])
    } else if (e.key === 'Escape') {
      setOpen(false)
      inputRef.current?.blur()
    }
  }

  // A shrinking result list can leave `active` past the end; clamp on read
  // rather than correcting it in an effect.
  const activeIndex = Math.min(active, Math.max(results.length - 1, 0))
  const showList = open && query.trim().length > 0

  return (
    <div ref={wrapRef} className="tmap-picker">
      <div className="ui-search">
        <Search size={14} aria-hidden="true" />
        <input
          ref={inputRef}
          type="text"
          value={query}
          disabled={disabled}
          placeholder="Search by IP or hostname…"
          aria-label="Search a device to place on the canvas"
          onChange={(e) => { setQuery(e.target.value); setActive(0); setOpen(true) }}
          onFocus={() => setOpen(true)}
          onKeyDown={onKeyDown}
        />
      </div>

      {showList && (
        <div className="tmap-picker-list ui-cmdk-list" role="listbox">
          {results.length === 0 ? (
            <div className="ui-cmdk-empty">No device matches “{query.trim()}”</div>
          ) : results.map((entry, i) => {
            const d = entry.device
            const Icon = DEVICE_ICONS[deviceIconKey(d)]
            const placed = placedDeviceIds.has(d.id)
            const role = deviceTypeLabel(d.device_type)
            return (
              <button
                key={d.id}
                type="button"
                role="option"
                aria-selected={i === activeIndex}
                className="ui-cmdk-item"
                data-active={i === activeIndex}
                onMouseEnter={() => setActive(i)}
                onClick={() => choose(entry)}
              >
                <Icon size={14} aria-hidden="true" />
                <span className="ui-cmdk-label">
                  {deviceName(d)}
                  {(d.display_name || d.hostname) && <span className="ui-cmdk-meta">{d.ip_address}</span>}
                </span>
                {role && <span className="tmap-picker-role">{role}</span>}
                {placed
                  ? <span className="tmap-picker-placed">On canvas</span>
                  : <CornerDownLeft size={12} className="ui-cmdk-enter" aria-hidden="true" />}
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}

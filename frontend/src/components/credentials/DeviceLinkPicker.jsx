import { deviceName } from '../../utils/device'
import { useMemo, useState } from 'react'
import { Search, AlertTriangle, Check } from 'lucide-react'

/**
 * Choose which devices a credential profile is attached to.
 *
 * A checklist rather than the combobox used on the topology canvas: a profile
 * normally covers a group of devices ("all core switches"), so the useful
 * question is "which of these are selected", not "find me one device".
 *
 * Devices that already hold a *different* SSH profile stay selectable but are
 * marked, because attaching this one displaces the other. The terminal and the
 * config worker each resolve a single SSH credential per device, so that
 * displacement is a real consequence and the operator should see it before
 * saving rather than discover it the next time a session fails to open.
 */

/** Same ranking as CommandPalette and the topology picker, so search agrees. */
function score(haystack, needle) {
  const h = (haystack || '').toLowerCase()
  const n = needle.toLowerCase()
  const idx = h.indexOf(n)
  if (idx === -1) return -1
  if (idx === 0) return 3
  if (h[idx - 1] === ' ' || h[idx - 1] === '-' || h[idx - 1] === '.') return 2
  return 1
}

export default function DeviceLinkPicker({
  devices,
  selectedIds,
  onChange,
  credentialId = null,
  disabled = false,
}) {
  const [query, setQuery] = useState('')
  const selected = useMemo(() => new Set(selectedIds), [selectedIds])

  const rows = useMemo(() => {
    const q = query.trim()
    const list = q
      ? devices
          .map((d) => {
            const s = Math.max(score(d.display_name, q), score(d.hostname, q), score(d.ip_address, q))
            return s < 0 ? null : { d, s }
          })
          .filter(Boolean)
          .sort((a, b) => b.s - a.s || a.d.ip_address.localeCompare(b.d.ip_address))
          .map((x) => x.d)
      : [...devices].sort((a, b) => {
          // Selected first so the current assignment is visible without
          // scrolling a thousand-device inventory.
          const sa = selected.has(a.id) ? 0 : 1
          const sb = selected.has(b.id) ? 0 : 1
          return sa - sb || (deviceName(a)).localeCompare(deviceName(b))
        })
    return list.slice(0, 200)
  }, [devices, query, selected])

  const toggle = (id) => {
    if (disabled) return
    const next = new Set(selected)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    onChange([...next])
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="relative flex items-center">
        <Search size={13} className="absolute left-2.5" style={{ color: 'var(--text-muted)' }} aria-hidden="true" />
        <input
          type="text"
          className="ui-input"
          style={{ paddingLeft: 28 }}
          placeholder="Search by hostname or IP"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          disabled={disabled}
          aria-label="Search devices"
        />
      </div>

      <div
        className="overflow-y-auto"
        style={{
          maxHeight: 220,
          border: '1px solid var(--border)',
          borderRadius: 'var(--r-md)',
          background: 'var(--bg-elevated)',
        }}
      >
        {rows.length === 0 ? (
          <p className="ui-meta m-0 px-3 py-4 text-center">No devices match “{query}”.</p>
        ) : (
          <ul className="m-0 p-0" style={{ listStyle: 'none' }}>
            {rows.map((d) => {
              const isOn = selected.has(d.id)
              const other = (d.credentials || []).find(
                (c) => c.type === 'ssh' && c.id !== credentialId
              )
              return (
                <li key={d.id}>
                  <label
                    className="flex items-center gap-2.5 px-3 py-2 cursor-pointer row-hover"
                    style={{ borderBottom: '1px solid var(--border)' }}
                  >
                    <input
                      type="checkbox"
                      className="ui-check shrink-0"
                      checked={isOn}
                      onChange={() => toggle(d.id)}
                      disabled={disabled}
                    />
                    <span className="flex-1 min-w-0">
                      <span className="block text-[12.5px] truncate" style={{ color: 'var(--text-primary)' }}>
                        {deviceName(d)}
                      </span>
                      {(d.display_name || d.hostname) && (
                        <span className="ui-meta ui-cell-mono">{d.ip_address}</span>
                      )}
                    </span>
                    {other && (
                      <span
                        className="flex items-center gap-1 shrink-0 text-[11px]"
                        style={{ color: isOn ? 'var(--warning)' : 'var(--text-muted)' }}
                        title={`Currently uses “${other.name}”. Selecting this device replaces it.`}
                      >
                        <AlertTriangle size={11} aria-hidden="true" />
                        {isOn ? `replaces ${other.name}` : other.name}
                      </span>
                    )}
                    {isOn && !other && (
                      <Check size={12} className="shrink-0" style={{ color: 'var(--success)' }} aria-hidden="true" />
                    )}
                  </label>
                </li>
              )
            })}
          </ul>
        )}
      </div>

      <p className="ui-meta m-0">
        {selected.size === 0
          ? 'No devices selected — the profile is saved but attached to nothing.'
          : `${selected.size} device${selected.size !== 1 ? 's' : ''} selected`}
        {rows.length === 200 && ' · showing the first 200, use search to narrow'}
      </p>
    </div>
  )
}

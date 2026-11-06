// Shared display formatters.
// Every one of these returns a readable placeholder rather than letting
// `null` / `undefined` reach the screen.

export const NA = 'N/A'

/** Returns `value` when it carries information, otherwise a placeholder. */
export function orNA(value, placeholder = NA) {
  if (value === null || value === undefined) return placeholder
  const s = String(value).trim()
  if (s === '' || s === 'null' || s === 'undefined') return placeholder
  // Trimmed, not raw: an agent answering sysLocation with a single space
  // would otherwise render as a blank with no placeholder.
  return typeof value === 'string' ? s : value
}

export function fmtDateTime(ts, placeholder = NA) {
  if (!ts) return placeholder
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return placeholder
  return d.toLocaleString([], {
    year: 'numeric', month: 'short', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  })
}

export function fmtDate(ts, placeholder = NA) {
  if (!ts) return placeholder
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return placeholder
  return d.toLocaleDateString([], { year: 'numeric', month: 'short', day: '2-digit' })
}

export function fmtClock(ts, placeholder = '—') {
  if (!ts) return placeholder
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return placeholder
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

/** Compact "how long ago" label for activity feeds. */
export function fmtRelative(ts, placeholder = NA) {
  if (!ts) return placeholder
  const d = new Date(ts)
  if (Number.isNaN(d.getTime())) return placeholder
  const secs = Math.floor((Date.now() - d.getTime()) / 1000)
  if (secs < 5) return 'just now'
  if (secs < 60) return `${secs}s ago`
  const mins = Math.floor(secs / 60)
  if (mins < 60) return `${mins}m ago`
  const hrs = Math.floor(mins / 60)
  if (hrs < 24) return `${hrs}h ago`
  const days = Math.floor(hrs / 24)
  if (days < 30) return `${days}d ago`
  return fmtDate(ts)
}

export function fmtBytes(b) {
  const n = Number(b)
  if (!Number.isFinite(n)) return NA
  if (n >= 1e12) return `${(n / 1e12).toFixed(1)} TB`
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)} GB`
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)} MB`
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)} KB`
  return `${n} B`
}

/** Seconds → "3d 4h" / "4h 12m" / "12m". */
export function fmtUptime(seconds, placeholder = '—') {
  const n = Number(seconds)
  if (!Number.isFinite(n) || n <= 0) return placeholder
  const d = Math.floor(n / 86400)
  const h = Math.floor((n % 86400) / 3600)
  const m = Math.floor((n % 3600) / 60)
  if (d > 0) return `${d}d ${h}h`
  if (h > 0) return `${h}h ${m}m`
  return `${m}m`
}

export function fmtPercent(value, digits = 1, placeholder = '—') {
  const n = Number(value)
  if (!Number.isFinite(n)) return placeholder
  return `${n.toFixed(digits)}%`
}

/**
 * Client-side CSV export. Purely a browser download — it serialises rows the
 * user is already looking at and makes no additional API call.
 */
export function downloadCsv(filename, columns, rows) {
  const escape = (v) => {
    const s = v === null || v === undefined ? '' : String(v)
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
  }
  const body = [
    columns.map((c) => escape(c.label)).join(','),
    ...rows.map((row) => columns.map((c) => escape(c.value(row))).join(',')),
  ].join('\n')

  const url = URL.createObjectURL(new Blob([body], { type: 'text/csv;charset=utf-8;' }))
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
}

/** Bytes per second, for interface throughput. Decimal units, as vendors
 *  quote link speeds in decimal (a "1 GbE" port is 10^9, not 2^30). */
export function fmtRate(bps) {
  const n = Number(bps) || 0
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)} GB/s`
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)} MB/s`
  if (n >= 1e3) return `${(n / 1e3).toFixed(0)} kB/s`
  return `${n.toFixed(0)} B/s`
}

/* Bits per second, not bytes. Interface counters are octets and the rate
   derived from them is conventionally quoted in bits -- a "1 Gbit" link
   moves 125 MB/s, and showing the byte figure next to the line speed
   invites the reader to conclude the link is running at an eighth of its
   capacity. Decimal multiples, as every datasheet uses for line rates. */
export function fmtBits(bps) {
  const n = Number(bps) || 0
  if (n >= 1e9) return `${(n / 1e9).toFixed(2)} Gbps`
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)} Mbps`
  if (n >= 1e3) return `${(n / 1e3).toFixed(0)} kbps`
  return `${n.toFixed(0)} bps`
}

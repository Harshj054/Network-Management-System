// Discovered-link protocols (Task 6.2). Mirrors GET /topology/legend; kept
// here too so the canvas can colour links before that request returns.
export const LINK_LEGEND = [
  { protocol: 'lldp', label: 'LLDP', confidence: 95, color: '#2563eb' },
  { protocol: 'cdp', label: 'CDP', confidence: 95, color: '#0891b2' },
  { protocol: 'fdp', label: 'FDP', confidence: 90, color: '#7c3aed' },
  { protocol: 'sonmp', label: 'SONMP', confidence: 85, color: '#c026d3' },
  { protocol: 'fdb', label: 'MAC table', confidence: 70, color: '#16a34a' },
  { protocol: 'gateway', label: 'Gateway', confidence: 45, color: '#ca8a04' },
  { protocol: 'arp', label: 'ARP', confidence: 35, color: '#ea580c' },
  { protocol: 'inferred', label: 'Inferred', confidence: 15, color: '#94a3b8' },
  { protocol: 'manual', label: 'Manual', confidence: null, color: '#7C756E' },
]

const BY_PROTO = Object.fromEntries(LINK_LEGEND.map((l) => [l.protocol, l]))

export function protocolOf(link) {
  if (link.link_type === 'manual') return 'manual'
  return link.protocol || 'arp'
}

export function protocolMeta(p) {
  return BY_PROTO[p] || { protocol: p, label: (p || 'unknown').toUpperCase(), color: '#94a3b8' }
}

/* Colour by protocol; certainty by weight and dash: solid for 70+, dashed
   below that, dotted under 30. Manual links keep their dashed look. */
export function linkStyle(link) {
  const p = protocolOf(link)
  const meta = protocolMeta(p)
  if (p === 'manual') {
    return { stroke: meta.color, strokeWidth: 1.2, strokeDasharray: '5 4', opacity: 0.75 }
  }
  const c = link.confidence ?? 35
  return {
    stroke: meta.color,
    strokeWidth: c >= 85 ? 2.2 : c >= 55 ? 1.6 : 1.1,
    strokeDasharray: c >= 70 ? undefined : c >= 30 ? '6 4' : '2 4',
    opacity: c >= 55 ? 0.95 : 0.7,
  }
}

export function fmtTime(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString()
}

// Geo markers (Task 7.2).
export const STATUS_COLOR = {
  down: '#dc2626', unknown: '#d97706', up: '#16a34a', empty: '#94a3b8',
}

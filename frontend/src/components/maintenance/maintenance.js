import { ORG_TZ, fmtIst } from '../polling/polling'

/* Maintenance windows (Task 3.1): shared helpers. Every time is IST. */

export const MAINT_COLOR = 'var(--plum)'
export const MAINT_BG = 'color-mix(in srgb, var(--plum) 16%, transparent)'

export const WINDOW_COMPONENTS = [
  { key: 'availability', label: 'Availability (ping)' },
  { key: 'system', label: 'CPU, memory, uptime' },
  { key: 'interfaces', label: 'Interfaces' },
  { key: 'storage', label: 'Storage' },
  { key: 'processes', label: 'Processes and software' },
  { key: 'vendor', label: 'Vendor data' },
  { key: 'inventory', label: 'Inventory' },
]

export const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

export const STATE_TONE = { active: 'accent', upcoming: 'warning', disabled: 'neutral', ended: 'neutral' }
export const STATE_LABEL = { active: 'In progress', upcoming: 'Scheduled', disabled: 'Disabled', ended: 'Ended' }

/* datetime-local carries no zone; the form is in IST, so the offset is ours. */
export const asIst = (v) => (v ? `${v}:00+05:30` : null)
export function toIstLocal(iso) {
  if (!iso) return ''
  return new Date(iso).toLocaleString('sv-SE', { timeZone: ORG_TZ, hour12: false }).slice(0, 16).replace(' ', 'T')
}

export function effectsText(w) {
  const parts = []
  if (w.suppress_polling) parts.push('polling')
  if (w.suppress_alarms) parts.push('alarms')
  if (w.pause_sla) parts.push('SLA clock')
  return parts.length ? `Pauses ${parts.join(', ')}` : ''
}

export function componentsText(components) {
  if (!components || !components.length) return 'Whole device'
  return components.map((c) => WINDOW_COMPONENTS.find((x) => x.key === c)?.label || c).join(', ')
}

export function fmtSpan(s, e) {
  return `${fmtIst(s)} → ${fmtIst(e, !sameIstDay(s, e))}`
}

export function istDay(iso) {
  return new Date(iso).toLocaleDateString('en-IN', {
    timeZone: ORG_TZ, weekday: 'long', day: 'numeric', month: 'long', year: 'numeric',
  })
}

function sameIstDay(a, b) {
  return istDay(a) === istDay(b)
}

export function fmtMinutes(m) {
  const h = Math.floor(m / 60)
  const r = m % 60
  if (h && r) return `${h} h ${r} min`
  return h ? `${h} h` : `${r} min`
}

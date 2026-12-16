import { SEVERITY_META } from '../ui/severity'
/**
 * Shared vocabulary for the device estate views.
 *
 * The blank renderer is here rather than inline in two components because
 * the rule it encodes is a decision, not a formatting detail: a field the
 * estate has never populated is shown as an em-dash and nothing else. No
 * "unknown", no "N/A", no guess. 93% of this estate has no hostname and
 * almost none of it has a model, and a placeholder that reads like a value
 * would turn that gap into an assertion once the table is exported.
 */

export const BLANK = '—'

/** An unrecorded value, rendered so it cannot be mistaken for a recorded one. */
export function blank(value) {
  if (value === null || value === undefined || value === '') return null
  return value
}

export const STATUS_STYLE = {
  up: { background: 'var(--success-dim)', color: 'var(--success)' },
  down: { background: 'var(--danger-dim)', color: 'var(--danger)' },
  unknown: { background: 'var(--bg-hover)', color: 'var(--text-secondary)' },
}

export const SNMP_STYLE = {
  on: { background: 'var(--success-dim)', color: 'var(--success)' },
  off: { background: 'var(--bg-hover)', color: 'var(--text-secondary)' },
  unknown: { background: 'var(--bg-hover)', color: 'var(--text-secondary)' },
}

/* Alarm severities (RFP #11): the same four colours as SeverityBadge. */
export const SEVERITY_STYLE = Object.fromEntries(
  Object.entries(SEVERITY_META).map(([k, m]) => [k, { background: m.bg, color: m.fg }]),
)

/** Identity fields the dossier reports on, in the order it reports them. */
export const IDENTITY_FIELDS = [
  { key: 'hostname', label: 'Name' },
  { key: 'vendor', label: 'Vendor' },
  { key: 'model', label: 'Model' },
  { key: 'os_info', label: 'Operating system' },
  { key: 'device_type', label: 'Device type' },
  { key: 'location', label: 'Location' },
  { key: 'status', label: 'Reachability' },
  { key: 'snmp_status', label: 'SNMP' },
]

export const DEVICE_TYPE_LABELS = {
  router: 'Router',
  switch: 'Switch',
  firewall: 'Firewall',
  access_point: 'Access point',
  server: 'Server',
  pc: 'PC',
  printer: 'Printer',
  phone: 'Phone',
  other: 'Other',
  untagged: 'Not recorded',
}

export function deviceTypeLabel(value) {
  if (!value) return null
  return DEVICE_TYPE_LABELS[value] || value
}

/**
 * How long something has been open, in the largest sensible unit.
 *
 * Hours past a couple of days stops being readable: "3215 hours" is a real
 * number from this estate and nobody reads it as four and a half months.
 */
export function fmtHours(hours) {
  if (hours === null || hours === undefined) return null
  if (hours < 1) return `${Math.round(hours * 60)} min`
  if (hours < 48) return `${hours.toFixed(hours < 10 ? 1 : 0)} h`
  const days = hours / 24
  if (days < 60) return `${days.toFixed(days < 10 ? 1 : 0)} days`
  return `${(days / 30.44).toFixed(1)} months`
}

/** A metric value, at a precision that does not imply false accuracy. */
export function fmtMetric(value) {
  if (value === null || value === undefined) return null
  if (Number.isInteger(value)) return value.toLocaleString()
  if (Math.abs(value) >= 1000) return Math.round(value).toLocaleString()
  if (Math.abs(value) < 0.01) return value.toExponential(2)
  return value.toFixed(2)
}

export const METRIC_LABELS = {
  cpu_load: 'CPU load',
  cpu_utilization: 'CPU utilisation',
  memory_utilization: 'Memory utilisation',
  uptime: 'Uptime',
  if_in_bytes: 'Interface bytes in',
  if_out_bytes: 'Interface bytes out',
  if_err_in: 'Interface errors in',
  if_err_out: 'Interface errors out',
  if_oper_status: 'Interface operational status',
  storage_total_bytes: 'Storage total',
  storage_used_bytes: 'Storage used',
  storage_used_pct: 'Storage used %',
  proc_cpu_time: 'Process CPU time',
  proc_mem_kb: 'Process memory',
  proc_status: 'Process status',
}

export function metricLabel(name) {
  return METRIC_LABELS[name] || name
}

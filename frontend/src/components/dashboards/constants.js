import api from '../../api'

export const GRID = 12
export const ROW_H = 70

export const WIDGET_TYPES = [
  { value: 'tile', label: 'Summary tile' },
  { value: 'table', label: 'Table' },
  { value: 'line', label: 'Line chart' },
  { value: 'area', label: 'Area chart' },
  { value: 'bar', label: 'Bar chart' },
  { value: 'pie', label: 'Pie chart' },
  { value: 'gauge', label: 'Gauge' },
  { value: 'topn', label: 'Top N' },
  { value: 'map', label: 'Map' },
  { value: 'alarms', label: 'Alarm list' },
  { value: 'kpi', label: 'KPI' },
]

export const SOURCES = [
  { value: 'metric', label: 'Metric' },
  { value: 'availability', label: 'Availability' },
  { value: 'alarms', label: 'Alarms' },
  { value: 'devices', label: 'Devices' },
  { value: 'kpi', label: 'KPI' },
  { value: 'qos', label: 'WAN QoS probes' },
  { value: 'lifecycle', label: 'Lifecycle (EoL / EoS)' },
]

export const METRICS = [
  'cpu_utilization', 'memory_utilization', 'storage_used_pct', 'if_in_bps', 'if_out_bps',
  'if_in_util_pct', 'if_out_util_pct', 'ping_rtt_ms', 'ping_loss_pct',
]
export const QOS_METRICS = ['rtt_ms', 'jitter_ms', 'loss_pct', 'latency_ms', 'response_ms']
export const AGGREGATIONS = ['avg', 'max', 'min', 'p95', 'sum', 'last', 'count']
export const PERIODS = ['1h', '6h', '24h', '7d', '30d', '90d', '365d']
export const GROUP_BY = ['none', 'device', 'vendor', 'device_type', 'location', 'site', 'status',
  'severity', 'interface', 'source', 'op_type']
export const FILTER_KEYS = [
  { key: 'period', label: 'Period' },
  { key: 'group_id', label: 'Device group' },
  { key: 'location', label: 'Location' },
  { key: 'device_type', label: 'Device type' },
  { key: 'vendor', label: 'Vendor' },
  { key: 'site_id', label: 'Site' },
  { key: 'device_ids', label: 'Device IDs' },
]
export const LEVELS = ['green', 'amber', 'red', 'info']
export const OPS = [
  { value: 'gt', label: '>' }, { value: 'gte', label: '≥' }, { value: 'lt', label: '<' },
  { value: 'lte', label: '≤' }, { value: 'eq', label: '=' },
]

export const LEVEL_COLOR = {
  green: 'var(--success)', amber: 'var(--warning)', red: 'var(--danger)', info: 'var(--accent)',
  unknown: 'var(--text-muted)',
}
export const LEVEL_BG = {
  green: 'var(--success-dim)', amber: 'var(--warning-dim)', red: 'var(--danger-dim)',
  info: 'var(--accent-dim)', unknown: 'var(--bg-hover)',
}
export const ZONE_LABEL = { green: 'Green', amber: 'Amber', red: 'Red', unknown: 'No data' }

export const SERIES_COLORS = ['#6366f1', '#14b8a6', '#f59e0b', '#ef4444', '#8b5cf6', '#0ea5e9',
  '#84cc16', '#ec4899', '#64748b', '#f97316']

/** Route id <-> API location. Predefined dashboards are `p-<key>`. */
export function parseId(id) {
  if (id && id.startsWith('p-')) return { predefined: true, key: id.slice(2), base: `/dashboards/predefined/${id.slice(2)}` }
  return { predefined: false, key: Number(id), base: `/dashboards/${id}` }
}
export const routeId = (d) => (d.predefined ? `p-${d.key}` : String(d.id))

export function fmtValue(v, unit) {
  if (v === null || v === undefined || v === '') return '—'
  if (typeof v === 'number') {
    const abs = Math.abs(v)
    let s
    if (unit === 'bps' || unit === 'b/s') {
      const u = ['b/s', 'kb/s', 'Mb/s', 'Gb/s', 'Tb/s']
      let x = v, i = 0
      while (Math.abs(x) >= 1000 && i < u.length - 1) { x /= 1000; i++ }
      return `${x.toFixed(x >= 100 ? 0 : 1)} ${u[i]}`
    }
    s = abs >= 1000 ? v.toLocaleString(undefined, { maximumFractionDigits: 0 })
      : abs >= 10 ? v.toFixed(1) : v.toFixed(2)
    return unit ? `${s}${unit === '%' ? '%' : ` ${unit}`}` : s
  }
  return String(v)
}

/** Fetch a file with the session token and save it. */
export async function download(url, params, fallbackName) {
  const r = await api.get(url, { params, responseType: 'blob' })
  const cd = r.headers?.['content-disposition'] || ''
  const m = /filename="?([^";]+)"?/.exec(cd)
  const name = m ? m[1] : fallbackName
  const href = URL.createObjectURL(r.data)
  const a = document.createElement('a')
  a.href = href
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(href), 2000)
}

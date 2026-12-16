export function fmtBps(v) {
  if (v === null || v === undefined) return '—'
  const units = ['bps', 'kbps', 'Mbps', 'Gbps', 'Tbps']
  let n = Number(v)
  let i = 0
  while (Math.abs(n) >= 1000 && i < units.length - 1) { n /= 1000; i += 1 }
  return `${n.toFixed(n >= 100 || i === 0 ? 0 : 1)} ${units[i]}`
}

export function fmtNum(v, unit = '', digits = 1) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return '—'
  return `${Number(v).toFixed(digits)}${unit ? ` ${unit}` : ''}`
}

export const SOURCE_LABEL = { ipsla: 'Cisco IP SLA', rpm: 'Juniper RPM', nqa: 'Huawei NQA', nms: 'NMS ICMP' }
export const OP_LABEL = {
  icmp: 'ICMP echo', 'udp-jitter': 'UDP jitter', 'icmp-jitter': 'ICMP jitter', udp: 'UDP echo',
  http: 'HTTP', tcp: 'TCP connect', dns: 'DNS', ftp: 'FTP', dhcp: 'DHCP', other: 'Other',
}
export const QOS_METRIC_LABEL = {
  qos_rtt_ms: 'RTT (ms)', qos_jitter_ms: 'Jitter (ms)', qos_loss_pct: 'Loss (%)',
  qos_latency_ms: 'Latency (ms)', qos_response_ms: 'Response (ms)',
}
export const SERIES_COLORS = ['#3b82f6', '#f59e0b', '#ef4444', '#10b981', '#8b5cf6']

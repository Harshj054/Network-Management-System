// CSV helpers for discovery and custom-field imports (Task 6.1).

/** Split CSV text into rows of cells. Handles quotes, "" escapes, CRLF. */
export function parseCsvRows(text) {
  const rows = []
  let row = []
  let cell = ''
  let quoted = false
  const s = String(text).replace(/^\uFEFF/, '')
  for (let i = 0; i < s.length; i += 1) {
    const ch = s[i]
    if (quoted) {
      if (ch === '"') {
        if (s[i + 1] === '"') { cell += '"'; i += 1 } else quoted = false
      } else cell += ch
    } else if (ch === '"') quoted = true
    else if (ch === ',' || ch === ';' || ch === '\t') { row.push(cell); cell = '' }
    else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && s[i + 1] === '\n') i += 1
      row.push(cell); rows.push(row); row = []; cell = ''
    } else cell += ch
  }
  if (cell !== '' || row.length) { row.push(cell); rows.push(row) }
  return rows
    .map((r) => r.map((c) => c.trim()))
    .filter((r) => r.some((c) => c !== ''))
}

const IP4 = /^\d{1,3}(\.\d{1,3}){3}$/
export const looksLikeIp = (v) => {
  const t = String(v || '').trim()
  if (IP4.test(t)) return t.split('.').every((p) => Number(p) <= 255)
  return t.includes(':') && /^[0-9a-f:.]+$/i.test(t)
}

/** True when the first row is a header: more than one column, or a non-IP cell. */
export function hasHeader(rows) {
  if (!rows.length) return false
  const first = rows[0]
  if (first.length === 1) return !looksLikeIp(first[0])
  return !first.some(looksLikeIp)
}

/**
 * Build {ip, values} rows from CSV rows (after the header) and a
 * mapping {columnIndex: target}. Returns {rows, ips, errors, duplicates}.
 */
export function buildMappedRows(dataRows, mapping) {
  const ipCol = Object.keys(mapping).find((k) => mapping[k] === 'ip')
  const out = []
  const ips = []
  const errors = []
  const seen = new Set()
  let duplicates = 0
  if (ipCol === undefined) return { rows: out, ips, errors: ['Map one column to “IP address”.'], duplicates }
  dataRows.forEach((r, i) => {
    const ip = (r[Number(ipCol)] || '').trim()
    if (!ip) return
    if (!looksLikeIp(ip)) { errors.push(`Row ${i + 2}: “${ip}” is not an IP address`); return }
    if (seen.has(ip)) { duplicates += 1; return }
    seen.add(ip)
    const values = {}
    Object.entries(mapping).forEach(([col, target]) => {
      if (!target || target === 'ip') return
      const v = r[Number(col)]
      if (v !== undefined && v !== '') values[target] = v
    })
    ips.push(ip)
    out.push({ ip, values })
  })
  return { rows: out, ips, errors, duplicates }
}

/** {columnIndex: target} from the server's {header: target} suggestion. */
export function mappingFromSuggestion(headers, suggestion) {
  const m = {}
  headers.forEach((h, i) => { if (suggestion?.[h]) m[i] = suggestion[h] })
  return m
}

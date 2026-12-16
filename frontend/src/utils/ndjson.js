/**
 * Streams an NDJSON response (one JSON object per line) from the API,
 * calling onRow for each parsed line as it arrives. Used by the SNMP walk
 * and the reachability monitor (Task 5.2). Throws on a non-2xx answer with
 * the server's `detail`; an AbortError propagates for the caller to ignore.
 */
export async function streamNdjson(url, { signal, onRow }) {
  const res = await fetch(url, {
    headers: { Authorization: `Bearer ${localStorage.getItem('nms_token') || ''}` },
    signal,
  })
  if (!res.ok) {
    if (res.status === 401) { window.location.href = '/login'; return }
    let detail = `The server answered ${res.status}`
    try {
      const body = await res.json()
      detail = typeof body.detail === 'string' ? body.detail : detail
    } catch { /* not JSON */ }
    throw new Error(detail)
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let nl
    while ((nl = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, nl).trim()
      buf = buf.slice(nl + 1)
      if (line) {
        try { onRow(JSON.parse(line)) } catch { /* a malformed line is skipped */ }
      }
    }
  }
  if (buf.trim()) {
    try { onRow(JSON.parse(buf)) } catch { /* ignore */ }
  }
}

/** Download rows as CSV. `columns` is [[header, row => value], ...]. */
export function downloadCsv(filename, columns, rows) {
  const esc = (v) => {
    const s = v === null || v === undefined ? '' : String(v)
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
  }
  const lines = [columns.map(([h]) => esc(h)).join(',')]
  for (const r of rows) lines.push(columns.map(([, f]) => esc(f(r))).join(','))
  const blob = new Blob([lines.join('\r\n') + '\r\n'], { type: 'text/csv;charset=utf-8' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}

export const istTime = (iso) => (iso
  ? new Date(iso).toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  })
  : '')

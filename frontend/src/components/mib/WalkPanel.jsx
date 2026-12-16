import { useEffect, useMemo, useRef, useState } from 'react'
import { Download, ListTree, Square } from 'lucide-react'
import { Button, Callout, Card, CardHeader, SearchInput } from '../ui'
import { downloadCsv, streamNdjson } from '../../utils/ndjson'

/**
 * SNMP walk of a subtree (Task 5.2, RFP #27): GETBULK or GETNEXT, streamed
 * row by row from the server with a row cap. Stop aborts the request, which
 * ends the walk on the server.
 */
export default function WalkPanel({ ip, community, oid }) {
  const [root, setRoot] = useState(oid || '1.3.6.1.2.1.1')
  const [mode, setMode] = useState('bulk')
  const [maxRows, setMaxRows] = useState(1000)
  const [rows, setRows] = useState([])
  const [summary, setSummary] = useState(null)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState('')
  const abortRef = useRef(null)

  useEffect(() => () => abortRef.current?.abort(), [])

  const start = async () => {
    abortRef.current?.abort()
    const ctrl = new AbortController()
    abortRef.current = ctrl
    setRows([]); setSummary(null); setError(''); setRunning(true)
    const buf = []
    let flush = null
    const push = () => { flush = null; setRows([...buf]) }
    try {
      const qs = new URLSearchParams({
        ip, oid: root.trim(), community: community || 'public', mode, max_rows: String(maxRows),
      })
      await streamNdjson(`/api/v1/snmp/walk?${qs}`, {
        signal: ctrl.signal,
        onRow: (r) => {
          if (r.done) { setSummary(r); return }
          buf.push(r)
          if (!flush) flush = setTimeout(push, 150)
        },
      })
    } catch (err) {
      if (err.name !== 'AbortError') setError(err.message || 'The walk failed')
      else setSummary((s) => s || { rows: buf.length, stopped: true })
    } finally {
      if (flush) clearTimeout(flush)
      setRows([...buf])
      if (abortRef.current === ctrl) setRunning(false)
    }
  }

  const stop = () => abortRef.current?.abort()

  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase()
    if (!q) return rows
    return rows.filter((r) => r.oid.includes(q) || String(r.value).toLowerCase().includes(q) || r.type.toLowerCase().includes(q))
  }, [rows, filter])

  const exportCsv = () => downloadCsv(`snmpwalk-${ip}-${root}.csv`,
    [['oid', (r) => r.oid], ['type', (r) => r.type], ['value', (r) => r.value]], rows)

  return (
    <Card className="p-4 shrink-0">
      <CardHeader
        title="Walk"
        action={(
          <div className="flex items-center gap-2">
            <Button variant="ghost" size="sm" icon={Download} onClick={exportCsv} disabled={!rows.length}>CSV</Button>
            {running
              ? <Button variant="danger" size="sm" icon={Square} onClick={stop}>Stop</Button>
              : <Button variant="primary" size="sm" icon={ListTree} onClick={start} disabled={!ip || !/^\.?\d+(\.\d+)+$/.test(root.trim())}>Walk</Button>}
          </div>
        )}
      />
      <div className="flex flex-wrap items-end gap-3 mt-3">
        <div className="flex flex-col gap-1" style={{ flex: '1 1 200px' }}>
          <label className="ui-eyebrow" htmlFor="walk-oid">Subtree OID</label>
          <input id="walk-oid" className="ui-input font-mono" value={root} disabled={running}
                 onChange={(e) => setRoot(e.target.value)} placeholder="1.3.6.1.2.1.2.2" />
        </div>
        <div className="flex flex-col gap-1">
          <label className="ui-eyebrow" htmlFor="walk-mode">Method</label>
          <select id="walk-mode" className="ui-select" style={{ width: 150 }} value={mode} disabled={running} onChange={(e) => setMode(e.target.value)}>
            <option value="bulk">GETBULK (fast)</option>
            <option value="next">GETNEXT</option>
          </select>
        </div>
        <div className="flex flex-col gap-1">
          <label className="ui-eyebrow" htmlFor="walk-max">Row limit</label>
          <input id="walk-max" className="ui-input ui-num" style={{ width: 100 }} type="number" min={1} max={10000} value={maxRows} disabled={running}
                 onChange={(e) => setMaxRows(Math.min(10000, Math.max(1, Number(e.target.value) || 1000)))} />
        </div>
      </div>
      {!ip && <Callout tone="info" className="mt-3">Select a target device to walk.</Callout>}
      {error && <Callout tone="danger" className="mt-3">{error}</Callout>}
      {(rows.length > 0 || running || summary) && (
        <>
          <div className="flex items-center gap-3 mt-3">
            <SearchInput value={filter} onChange={setFilter} placeholder="Filter rows" />
            <span className="ui-meta" aria-live="polite">
              {running ? `Walking… ${rows.length} rows` : summary
                ? `${summary.rows} row${summary.rows === 1 ? '' : 's'}${summary.seconds !== undefined ? ` in ${summary.seconds} s` : ''}${summary.truncated ? ` — stopped at the ${maxRows}-row limit` : ''}${summary.stopped ? ' — stopped' : ''}`
                : ''}
              {filter && ` · ${shown.length} shown`}
            </span>
          </div>
          {summary?.error && <Callout tone="warning" className="mt-2">{summary.error}</Callout>}
          <div className="mt-2 overflow-auto" style={{ maxHeight: 360, border: '1px solid var(--border-subtle)', borderRadius: 8 }}>
            <table className="ui-table">
              <thead><tr><th>OID</th><th>Type</th><th>Value</th></tr></thead>
              <tbody>
                {shown.slice(0, 2000).map((r) => (
                  <tr key={r.oid}>
                    <td className="font-mono text-[12px]">{r.oid}</td>
                    <td className="text-[12px]">{r.type}</td>
                    <td className="font-mono text-[12px] break-all">{r.value === '' ? '(empty)' : r.value}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {shown.length > 2000 && <p className="ui-meta p-2">Showing the first 2,000 rows; export CSV for all {shown.length}.</p>}
          </div>
        </>
      )}
    </Card>
  )
}

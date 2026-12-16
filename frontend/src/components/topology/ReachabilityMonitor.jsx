import { useMemo, useRef, useState, useEffect, useCallback } from 'react'
import { Download, Play, Radio, Square } from 'lucide-react'
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Button, Modal, TextField } from '../ui'
import { downloadCsv, istTime, streamNdjson } from '../../utils/ndjson'

/**
 * Continuous reachability monitor (Task 5.2, RFP #26): one ping per interval
 * from the NMS server, plotted live, with loss, RTT and jitter computed here
 * from the samples. Closing the window stops the ping on the server.
 */

const round = (v) => (v === null || v === undefined ? null : Math.round(v * 1000) / 1000)

function reachStats(samples) {
  const bySeq = new Map()
  for (const s of samples) {
    if (s.rtt_ms !== null || !bySeq.has(s.seq)) bySeq.set(s.seq, s.rtt_ms)
  }
  const seqs = [...bySeq.keys()].sort((a, b) => a - b)
  const rtts = seqs.map((k) => bySeq.get(k)).filter((v) => v !== null)
  const sent = seqs.length ? Math.max(seqs[seqs.length - 1], seqs.length) : 0
  let jitter = null
  if (rtts.length > 1) {
    let sum = 0
    for (let i = 1; i < rtts.length; i++) sum += Math.abs(rtts[i] - rtts[i - 1])
    jitter = sum / (rtts.length - 1)
  }
  return {
    sent,
    received: rtts.length,
    loss_pct: sent ? round((100 * (sent - rtts.length)) / sent) : null,
    rtt_min_ms: rtts.length ? round(Math.min(...rtts)) : null,
    rtt_avg_ms: rtts.length ? round(rtts.reduce((a, b) => a + b, 0) / rtts.length) : null,
    rtt_max_ms: rtts.length ? round(Math.max(...rtts)) : null,
    jitter_ms: round(jitter),
  }
}

function Stat({ label, value, unit }) {
  return (
    <div style={{ padding: '8px 12px', minWidth: 92, border: '1px solid var(--border)', borderRadius: 8, background: 'var(--bg-elevated, transparent)' }}>
      <div className="ui-meta">{label}</div>
      <div className="ui-num" style={{ fontSize: 16, fontWeight: 600 }}>
        {value === null || value === undefined ? '—' : value}{value !== null && value !== undefined && unit ? <span className="ui-meta"> {unit}</span> : null}
      </div>
    </div>
  )
}

export default function ReachabilityMonitor({ device, onClose }) {
  const [interval, setIntervalS] = useState(1)
  const [seconds, setSeconds] = useState(300)
  const [samples, setSamples] = useState([])
  const [summary, setSummary] = useState(null)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState(null)
  const abortRef = useRef(null)

  useEffect(() => () => abortRef.current?.abort(), [])

  const start = useCallback(async () => {
    abortRef.current?.abort()
    const ctrl = new AbortController()
    abortRef.current = ctrl
    setSamples([]); setSummary(null); setError(null); setRunning(true)
    const buf = []
    let flush = null
    const push = () => { flush = null; setSamples([...buf]) }
    try {
      const qs = new URLSearchParams({ interval: String(interval), seconds: String(seconds), timeout: '2' })
      await streamNdjson(`/api/devices/${device.id}/diagnostics/monitor?${qs}`, {
        signal: ctrl.signal,
        onRow: (row) => {
          if (row.done) { setSummary(row); return }
          buf.push(row)
          if (!flush) flush = setTimeout(push, 200)
        },
      })
    } catch (err) {
      if (err.name !== 'AbortError') setError(err.message || 'The monitor stopped')
    } finally {
      if (flush) clearTimeout(flush)
      setSamples([...buf])
      if (abortRef.current === ctrl) setRunning(false)
    }
  }, [device.id, interval, seconds])

  const stop = () => { abortRef.current?.abort(); setRunning(false) }

  const live = useMemo(() => reachStats(samples), [samples])
  const stats = summary && !running ? summary : live
  const chart = useMemo(() => samples.slice(-600).map((s) => ({ seq: s.seq, rtt: s.rtt_ms, lost: s.rtt_ms === null ? 0 : null })), [samples])

  const exportCsv = () => downloadCsv(
    `reachability-${device.ip_address}-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '')}.csv`,
    [['seq', (s) => s.seq], ['time_ist', (s) => istTime(s.at)], ['rtt_ms', (s) => (s.rtt_ms ?? '')], ['lost', (s) => (s.rtt_ms === null ? 1 : 0)]],
    samples,
  )

  return (
    <Modal open onClose={onClose} size="lg" icon={Radio} title={`Reachability monitor ${device.ip_address}`}
           description="Continuous ping from the NMS server: round-trip time, packet loss and jitter."
           footer={(
             <>
               <span className="diag-status mr-auto" aria-live="polite">
                 {running && <><span className="diag-dot is-running" />Monitoring… {live.sent} probe{live.sent === 1 ? '' : 's'}</>}
                 {!running && error && <><span className="diag-dot is-danger" />{error}</>}
                 {!running && !error && summary && <><span className={`diag-dot is-${summary.loss_pct ? (summary.received ? 'warning' : 'danger') : 'success'}`} />Finished: {summary.loss_pct ?? 0}% loss</>}
               </span>
               <Button variant="ghost" icon={Download} onClick={exportCsv} disabled={!samples.length}>Export CSV</Button>
               {running
                 ? <Button variant="danger" icon={Square} onClick={stop}>Stop</Button>
                 : <Button variant="primary" icon={Play} onClick={start}>Start</Button>}
               <Button onClick={onClose}>Close</Button>
             </>
           )}>
      <div className="space-y-3">
        <div className="flex items-end gap-3">
          <TextField label="Interval (s)" type="number" min={0.5} max={60} step={0.5} value={interval} disabled={running}
                     onChange={(e) => setIntervalS(Math.min(60, Math.max(0.5, Number(e.target.value) || 1)))} style={{ width: 110 }} />
          <TextField label="Duration (s)" type="number" min={5} max={3600} value={seconds} disabled={running}
                     onChange={(e) => setSeconds(Math.min(3600, Math.max(5, Number(e.target.value) || 300)))} style={{ width: 120 }} />
          <span className="ui-meta pb-2">At most one hour. Jitter is the mean change between consecutive replies.</span>
        </div>
        <div className="flex flex-wrap gap-2">
          <Stat label="Sent" value={stats.sent} />
          <Stat label="Received" value={stats.received} />
          <Stat label="Loss" value={stats.loss_pct} unit="%" />
          <Stat label="Min RTT" value={stats.rtt_min_ms} unit="ms" />
          <Stat label="Avg RTT" value={stats.rtt_avg_ms} unit="ms" />
          <Stat label="Max RTT" value={stats.rtt_max_ms} unit="ms" />
          <Stat label="Jitter" value={stats.jitter_ms} unit="ms" />
        </div>
        <div style={{ height: 220 }}>
          {chart.length ? (
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chart} margin={{ top: 8, right: 12, bottom: 0, left: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" />
                <XAxis dataKey="seq" tick={{ fontSize: 11 }} />
                <YAxis tick={{ fontSize: 11 }} unit=" ms" width={60} />
                <Tooltip formatter={(v, n) => (n === 'lost' ? ['lost', 'Probe'] : [`${v} ms`, 'RTT'])} labelFormatter={(l) => `Probe ${l}`} />
                <Line type="monotone" dataKey="rtt" stroke="var(--accent)" dot={false} isAnimationActive={false} connectNulls={false} />
                <Line dataKey="lost" stroke="var(--danger)" strokeWidth={0} dot={{ r: 3, fill: 'var(--danger)' }} isAnimationActive={false} />
              </LineChart>
            </ResponsiveContainer>
          ) : (
            <div className="ui-meta flex items-center justify-center h-full">{running ? 'Waiting for the first reply…' : 'Press Start to begin.'}</div>
          )}
        </div>
      </div>
    </Modal>
  )
}

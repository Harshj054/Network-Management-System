import { useCallback, useEffect, useState } from 'react'
import { Database, RefreshCw, RotateCcw } from 'lucide-react'
import api from '../../api'
import {
  Button, Callout, Card, CardHeader, ConfirmDialog, ErrorState, IconButton, PanelSkeleton,
  Tag, TextField, friendlyError, useToast,
} from '../ui'
import { fmtBytes } from '../../utils/format'
import { fmtIst } from './polling'

const TIER_NAME = {
  raw: 'Raw samples', '5m': '5-minute summaries', '1h': 'Hourly summaries', '1d': 'Daily summaries (IST days)',
}
const USED_FOR = {
  raw: '1H and 6H charts', '5m': 'Day charts', '1h': 'Week and Month charts', '1d': 'Year charts',
}

function fmtDays(d) {
  if (d % 365 === 0) return `${d / 365} year${d === 365 ? '' : 's'}`
  return `${d} days`
}

function fmtLag(s) {
  if (s == null) return '—'
  if (s < 120) return `${s} s`
  if (s < 7200) return `${Math.round(s / 60)} min`
  return `${(s / 3600).toFixed(1)} h`
}

/* datetime-local has no timezone; the form is in IST, so the offset is ours. */
const asIst = (v) => (v ? `${v}:00+05:30` : null)

/**
 * How long each detail level is kept, how far the summariser has got, and
 * a rebuild for a range. Retention is read-only here: it is set in .env.
 */
export default function RetentionPanel() {
  const toast = useToast()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      setData((await api.get('/metrics/rollup-status')).data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Retention status could not be loaded.'))
    }
  }, [])
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const rebuild = async () => {
    setBusy(true)
    try {
      await api.post('/metrics/rollups/rebuild', { start: asIst(start), end: asIst(end) })
      toast.success('Rebuild queued. The summariser runs it within a minute.')
      setConfirm(false)
      setTimeout(load, 5000)
    } catch (err) {
      toast.error(friendlyError(err, 'The rebuild could not be queued.'))
      setConfirm(false)
    } finally {
      setBusy(false)
    }
  }

  if (error) return <ErrorState description={error} onRetry={load} />
  if (!data) return <PanelSkeleton rows={5} />

  const worker = data.worker
  const last = data.last_rebuild

  return (
    <div className="space-y-4">
      <Card className="p-4">
        <CardHeader title="Data retention" action={<IconButton icon={RefreshCw} label="Refresh" onClick={load} />} />
        <p className="text-xs mt-1 mb-3" style={{ color: 'var(--text-muted)' }}>
          Old detail is summarised rather than thrown away: every summary keeps the average, minimum,
          maximum and last value of its bucket. Periods are set in the server's <code>.env</code>
          {' '}(<code>METRICS_RETENTION_*_DAYS</code>).
        </p>
        <div className="overflow-x-auto">
          <table className="ui-table w-full">
            <thead>
              <tr>
                <th>Detail level</th><th>Used for</th><th>Kept for</th><th>Oldest data</th>
                <th>Summarised up to</th><th>Behind by</th><th className="num">Disk</th>
              </tr>
            </thead>
            <tbody>
              {data.tiers.map((t) => (
                <tr key={t.tier}>
                  <td><strong>{TIER_NAME[t.tier]}</strong></td>
                  <td className="text-xs">{USED_FOR[t.tier]}</td>
                  <td>{fmtDays(t.retention_days)}</td>
                  <td className="text-xs">{t.oldest ? fmtIst(t.oldest) : '—'}</td>
                  <td className="text-xs">{t.tier === 'raw' ? 'live' : (t.done_until ? fmtIst(t.done_until) : 'not yet')}</td>
                  <td className="ui-num">{t.tier === 'raw' ? '—' : fmtLag(t.lag_seconds)}</td>
                  <td className="num ui-num">{fmtBytes(t.bytes)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="ui-meta mt-2 mb-0">
          Raw samples are stored in {data.raw_partitions} daily partition{data.raw_partitions === 1 ? '' : 's'};
          a whole day is removed at once when it ages out, and never before it has been summarised.
        </p>
        {worker ? (
          <p className="ui-meta mt-1 mb-0">
            Summariser last ran {fmtIst(worker.at)} ({worker.seconds} s).
            {worker.error && <Tag tone="danger" className="ml-2" title={worker.error}>Last pass failed</Tag>}
          </p>
        ) : (
          <Callout tone="warning" className="mt-3">
            The summariser has not reported. Check that the rollup container is running.
          </Callout>
        )}
      </Card>

      <Card className="p-4">
        <CardHeader title="Rebuild summaries" />
        <p className="text-xs mt-1 mb-3" style={{ color: 'var(--text-muted)' }}>
          Recomputes every summary in a range from the data beneath it, for example after a clock
          problem on the server. Each level is rebuilt only as far back as its source still exists,
          so nothing older is lost. Recorded in the audit trail.
        </p>
        <div className="flex flex-wrap items-end gap-3">
          <TextField label="From (IST)" type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} />
          <TextField label="To (IST)" type="datetime-local" value={end} onChange={(e) => setEnd(e.target.value)} />
          <Button icon={RotateCcw} disabled={!start || !end || start >= end} onClick={() => setConfirm(true)}>
            Rebuild…
          </Button>
        </div>
        {last && (
          <p className="ui-meta mt-3 mb-0">
            <Database size={12} className="inline mr-1" aria-hidden="true" />
            Last rebuild by {last.requested_by}: {fmtIst(last.start)} → {fmtIst(last.end)},{' '}
            {last.state === 'failed' ? `failed (${last.error})` : `${last.state || 'queued'}${last.seconds != null ? ` in ${last.seconds} s` : ''}`}
          </p>
        )}
      </Card>

      <ConfirmDialog
        open={confirm} onClose={() => setConfirm(false)} onConfirm={rebuild} loading={busy}
        title="Rebuild summaries?" confirmLabel="Rebuild"
        message={`Every 5-minute, hourly and daily summary between ${start.replace('T', ' ')} and ${end.replace('T', ' ')} IST will be recomputed.`}
      />
    </div>
  )
}

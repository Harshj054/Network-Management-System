import { useState } from 'react'
import { ShieldCheck, ShieldAlert, ShieldQuestion, Anchor, Info } from 'lucide-react'
import api from '../../api'
import { Button, Modal, Callout, Tooltip, useToast, friendlyError } from '../ui'
import { fmtDateTime } from '../../utils/format'

/**
 * Integrity state of the trail, and the control that re-checks it.
 *
 * The wording here is load-bearing. A hash chain proves that the rows present
 * are unmodified and in order; it cannot prove that rows are not missing from
 * the end, because a truncated chain verifies perfectly. Presenting a green
 * tick as "the trail is complete" would be the one dishonest thing this
 * feature could do, so the badge never says "complete" on its own — it pairs
 * chain state with anchor state, and anchors are what answer completeness.
 */

function tone(chain, anchors) {
  if (chain === false || anchors === false) return 'bad'
  if (chain === true && anchors === true) return 'good'
  return 'unknown'
}

const TONE_STYLE = {
  good: { background: 'var(--success-dim)', color: 'var(--success)', icon: ShieldCheck },
  bad: { background: 'var(--danger-dim)', color: 'var(--danger)', icon: ShieldAlert },
  unknown: { background: 'var(--bg-hover)', color: 'var(--text-secondary)', icon: ShieldQuestion },
}

export default function ChainStatus({ chain, canVerify, onRefresh }) {
  const toast = useToast()
  const [result, setResult] = useState(null)
  const [busy, setBusy] = useState(false)
  const [anchoring, setAnchoring] = useState(false)

  if (!chain) return null

  const anchors = chain.anchors || {}
  const state = tone(result?.ok ?? null, anchors.ok)
  const style = TONE_STYLE[state]
  const Icon = style.icon

  const verify = async () => {
    setBusy(true)
    try {
      const r = await api.post('/audit/verify')
      setResult(r.data)
      if (r.data.ok) toast.success('Chain verified', `${r.data.events_checked} events rehashed.`)
      else toast.error('Chain verification failed', r.data.first_break_reason)
      onRefresh?.()
    } catch (err) {
      toast.error('Could not verify the chain', friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  const anchor = async () => {
    setAnchoring(true)
    try {
      const r = await api.post('/audit/anchor')
      toast.success('Head published', `seq ${r.data.head_seq} written to ${r.data.file}.`)
      onRefresh?.()
    } catch (err) {
      toast.error('Could not write an anchor', friendlyError(err))
    } finally {
      setAnchoring(false)
    }
  }

  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <span
          className="ui-badge flex items-center gap-1.5"
          style={{ background: style.background, color: style.color }}
          title={
            result
              ? `Last checked ${result.events_checked} events`
              : 'Not verified in this session'
          }
        >
          <Icon size={12} aria-hidden="true" />
          {chain.event_count === 0
            ? 'No events yet'
            : <>
                <span className="ui-num">{chain.event_count.toLocaleString()}</span>
                {' events'}
              </>}
        </span>

        {chain.head_hash && (
          <Tooltip content={`Head: seq ${chain.head_seq} · ${chain.head_hash}`}>
            <span className="ui-meta ui-cell-mono">
              head {chain.head_hash.slice(0, 12)}…
            </span>
          </Tooltip>
        )}

        <span className="ui-meta flex items-center gap-1">
          <Anchor size={11} aria-hidden="true" />
          {anchors.anchors > 0
            ? `${anchors.anchors} anchor${anchors.anchors !== 1 ? 's' : ''} ${anchors.ok ? 'match' : 'MISMATCH'}`
            : 'no anchors'}
        </span>

        {canVerify && (
          <>
            <Button size="sm" variant="ghost" onClick={verify} loading={busy}>
              Verify
            </Button>
            <Button size="sm" variant="ghost" onClick={anchor} loading={anchoring}>
              Anchor
            </Button>
          </>
        )}

        {result && (
          <Button size="sm" variant="ghost" icon={Info} onClick={() => setResult({ ...result, open: true })}>
            Result
          </Button>
        )}
      </div>

      <Modal
        open={Boolean(result?.open)}
        onClose={() => setResult({ ...result, open: false })}
        title="Chain verification"
        icon={result?.ok ? ShieldCheck : ShieldAlert}
        iconTone={result?.ok ? undefined : 'danger'}
        size="md"
      >
        {result && (
          <div className="flex flex-col gap-3 text-[12.5px]">
            {result.ok ? (
              <Callout tone="success" icon={ShieldCheck}>
                {result.events_checked.toLocaleString()} events rehashed and
                every link matched.
              </Callout>
            ) : (
              <Callout tone="danger" icon={ShieldAlert}>
                Broken at seq {result.first_break_seq}: {result.first_break_reason}
              </Callout>
            )}

            {/* Printed every time, next to the result, because a bare green
                tick invites exactly the overclaim this check cannot support. */}
            <div className="flex flex-col gap-2">
              <div>
                <span className="ui-meta">This proves</span>
                <p className="m-0" style={{ color: 'var(--text-secondary)' }}>
                  {result.proves}
                </p>
              </div>
              <div>
                <span className="ui-meta">It does not prove</span>
                <p className="m-0" style={{ color: 'var(--text-secondary)' }}>
                  {result.does_not_prove}
                </p>
              </div>
            </div>

            <div>
              <span className="ui-meta">Anchors</span>
              {result.anchors?.anchors > 0 ? (
                <p className="m-0" style={{ color: 'var(--text-secondary)' }}>
                  {result.anchors.anchors} recorded,{' '}
                  {result.anchors.ok ? 'all still present and unchanged' : 'one or more do not match'}.
                  {result.anchors.oldest && (
                    <> Covering from {fmtDateTime(result.anchors.oldest)}.</>
                  )}
                </p>
              ) : (
                <p className="m-0" style={{ color: 'var(--warning)' }}>
                  {result.anchors?.note || 'None recorded.'}
                </p>
              )}
              {result.anchors?.note && result.anchors.anchors > 0 && (
                <p className="ui-meta m-0 mt-1">{result.anchors.note}</p>
              )}
            </div>

            {result.anchors?.failures?.length > 0 && (
              <ul className="m-0 pl-4" style={{ color: 'var(--danger)' }}>
                {result.anchors.failures.map((f) => (
                  <li key={f.head_seq}>seq {f.head_seq}: {f.reason}</li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Modal>
    </>
  )
}

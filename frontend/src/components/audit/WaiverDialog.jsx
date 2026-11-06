import { useState } from 'react'
import { FileCheck2, AlertTriangle } from 'lucide-react'
import api from '../../api'
import {
  Modal, Button, TextField, SelectField, Callout, useToast, friendlyError,
} from '../ui'

/**
 * Accept a finding, with a name against it and an end date.
 *
 * Two things this deliberately makes awkward:
 *
 * - An open-ended waiver needs a second, explicit action. A waiver with no
 *   end date is a permanent silent exception, which is the thing waivers
 *   exist to prevent.
 * - Waiving a whole check rather than one object is offered, but says in
 *   plain words that it is close to switching the check off.
 */

const PRESETS = [
  { value: 30, label: '30 days' },
  { value: 90, label: '90 days (one quarter)' },
  { value: 180, label: '180 days' },
  { value: 365, label: '1 year' },
  { value: 0, label: 'No expiry — needs confirmation' },
]

function isoAfter(days) {
  const d = new Date()
  d.setDate(d.getDate() + days)
  return d.toISOString()
}

export default function WaiverDialog({ open, onClose, finding, onCreated }) {
  const toast = useToast()
  const [reason, setReason] = useState('')
  const [days, setDays] = useState(90)
  const [scopeAll, setScopeAll] = useState(false)
  const [confirmOpenEnded, setConfirmOpenEnded] = useState(false)
  const [busy, setBusy] = useState(false)

  if (!finding) return null

  const openEnded = days === 0
  const reasonOk = reason.trim().length >= 10
  const ready = reasonOk && (!openEnded || confirmOpenEnded)

  const reset = () => {
    setReason(''); setDays(90); setScopeAll(false); setConfirmOpenEnded(false)
  }

  const submit = async () => {
    if (!ready) return
    setBusy(true)
    try {
      const body = {
        check_id: finding.check_id,
        reason: reason.trim(),
        expires_at: openEnded ? null : isoAfter(days),
        acknowledge_no_expiry: openEnded,
      }
      if (!scopeAll) {
        body.object_type = finding.object_type
        body.object_id = finding.object_id
        body.object_label = finding.object_label
      }
      await api.post('/audit/compliance/waivers', body)
      toast.success(
        'Waiver approved',
        'The finding is accepted from the next run. It stays in the report under “Accepted”.'
      )
      reset()
      onCreated?.()
      onClose?.()
    } catch (err) {
      toast.error('Could not approve the waiver',
        err?.response?.data?.detail || friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  const target = finding.object_label || finding.object_id

  return (
    <Modal
      open={open}
      onClose={() => { reset(); onClose?.() }}
      size="md"
      icon={FileCheck2}
      title="Accept this finding"
      description={`${finding.check_id} — ${finding.title}`}
      footer={
        <>
          <Button variant="ghost" onClick={() => { reset(); onClose?.() }} disabled={busy}>
            Cancel
          </Button>
          <Button onClick={submit} loading={busy} disabled={!ready}>
            Approve waiver
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <div
          className="p-3 text-[12.5px]"
          style={{
            background: 'var(--bg-elevated)',
            border: '1px solid var(--border)',
            borderRadius: 'var(--r-md)',
            color: 'var(--text-secondary)',
          }}
        >
          {finding.message || finding.title}
          {finding.expected && (
            <p className="ui-meta m-0 mt-2">Policy: {finding.expected}</p>
          )}
        </div>

        <TextField
          label="Why is this accepted?"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          placeholder="e.g. Switch is being replaced in Q1; backup is out of scope until then."
          help="Recorded against your name. This is the part an auditor reads."
          error={reason && !reasonOk ? 'At least 10 characters.' : undefined}
        />

        <SelectField
          label="Accepted for"
          value={days}
          onChange={(e) => { setDays(Number(e.target.value)); setConfirmOpenEnded(false) }}
        >
          {PRESETS.map((p) => (
            <option key={p.value} value={p.value}>{p.label}</option>
          ))}
        </SelectField>

        {openEnded && (
          <Callout tone="warning" icon={AlertTriangle}>
            <span className="flex flex-col gap-2">
              <span>
                A waiver with no end date never comes back for review. It is a
                permanent exception that looks like a decision.
              </span>
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  className="ui-check"
                  checked={confirmOpenEnded}
                  onChange={(e) => setConfirmOpenEnded(e.target.checked)}
                />
                <span>I understand, accept it indefinitely</span>
              </label>
            </span>
          </Callout>
        )}

        {finding.object_id && (
          <label className="flex items-start gap-2.5 cursor-pointer">
            <input
              type="checkbox"
              className="ui-check mt-0.5"
              checked={scopeAll}
              onChange={(e) => setScopeAll(e.target.checked)}
            />
            <span className="text-[12.5px]" style={{ color: 'var(--text-secondary)' }}>
              Apply to every object this check reports, not just{' '}
              <strong style={{ color: 'var(--text-primary)' }}>{target}</strong>
              <span className="ui-meta block">
                A whole-check waiver is close to switching the check off — the
                findings still appear, but nothing it reports will count again
                until the waiver expires.
              </span>
            </span>
          </label>
        )}

        <p className="ui-meta m-0">
          Waivers take effect at the next run and are never deleted — withdrawing
          one is recorded as a revocation, with a reason.
        </p>
      </div>
    </Modal>
  )
}

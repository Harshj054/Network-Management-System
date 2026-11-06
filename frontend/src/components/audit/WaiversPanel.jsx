import { useCallback, useEffect, useState } from 'react'
import { FileCheck2, Undo2, Clock, AlertTriangle } from 'lucide-react'
import api from '../../api'
import {
  Button, Modal, TextField, EmptyState, TableSkeleton, Callout,
  useToast, friendlyError,
} from '../ui'
import { fmtDate } from '../../utils/format'

/**
 * The accepted-risk register.
 *
 * Revoked waivers are listed by default rather than hidden. Who accepted
 * which risk, and who later withdrew that acceptance, is the record an
 * auditor asks for — a register that only shows what is currently in force
 * answers a different and less useful question.
 */

function state(w) {
  if (w.revoked_at) return { label: 'Revoked', tone: 'var(--text-muted)' }
  if (w.expired) return { label: 'Expired', tone: 'var(--text-muted)' }
  if (w.days_until_expiry !== null && w.days_until_expiry <= 14) {
    return { label: `Expires in ${w.days_until_expiry}d`, tone: 'var(--warning)' }
  }
  return { label: 'Active', tone: 'var(--success)' }
}

export default function WaiversPanel({ canApprove, onChanged }) {
  const toast = useToast()
  const [waivers, setWaivers] = useState([])
  const [loading, setLoading] = useState(true)
  const [revoking, setRevoking] = useState(null)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await api.get('/audit/compliance/waivers')
      setWaivers(r.data)
    } catch {
      setWaivers([])
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const revoke = async () => {
    if (reason.trim().length < 5) return
    setBusy(true)
    try {
      await api.post(`/audit/compliance/waivers/${revoking.id}/revoke`,
        { reason: reason.trim() })
      toast.success('Waiver revoked',
        'The finding returns at the next run. The waiver stays in the register.')
      setRevoking(null)
      setReason('')
      load()
      onChanged?.()
    } catch (err) {
      toast.error('Could not revoke the waiver',
        err?.response?.data?.detail || friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  const expiringSoon = waivers.filter(
    (w) => w.active && w.days_until_expiry !== null && w.days_until_expiry <= 14
  )
  const openEnded = waivers.filter((w) => w.active && !w.expires_at)

  if (loading) return <TableSkeleton rows={4} columns={4} dense />

  if (waivers.length === 0) {
    return (
      <EmptyState
        icon={FileCheck2}
        title="No waivers"
        description="Nothing has been accepted. When a finding is waived it stays in the report under “Accepted”, with the reason and the expiry, rather than disappearing."
      />
    )
  }

  return (
    <div className="flex flex-col gap-3">
      {expiringSoon.length > 0 && (
        <Callout tone="warning" icon={Clock}>
          {expiringSoon.length} waiver{expiringSoon.length !== 1 ? 's' : ''} expire
          {expiringSoon.length === 1 ? 's' : ''} within two weeks. The findings
          return automatically when they do.
        </Callout>
      )}
      {openEnded.length > 0 && (
        <Callout tone="warning" icon={AlertTriangle}>
          {openEnded.length} waiver{openEnded.length !== 1 ? 's have' : ' has'} no
          end date and will never come back for review.
        </Callout>
      )}

      <table className="ui-table ui-table-dense">
        <thead>
          <tr>
            <th scope="col" style={{ width: 92 }}>Check</th>
            <th scope="col" style={{ width: 170 }}>Scope</th>
            <th scope="col">Reason</th>
            <th scope="col" style={{ width: 150 }}>Approved</th>
            <th scope="col" style={{ width: 120 }}>State</th>
            {canApprove && <th scope="col" style={{ width: 90 }} />}
          </tr>
        </thead>
        <tbody>
          {waivers.map((w) => {
            const s = state(w)
            return (
              <tr key={w.id} style={{ opacity: w.revoked_at ? 0.65 : 1 }}>
                <td className="ui-cell-mono">{w.check_id}</td>
                <td className="truncate" title={w.object_label || 'every object'}>
                  {w.object_label || (
                    <span style={{ color: 'var(--warning)' }}>every object</span>
                  )}
                </td>
                <td style={{ color: 'var(--text-secondary)' }}>
                  {w.reason}
                  {w.revoke_reason && (
                    <span className="ui-meta block">
                      Revoked by {w.revoked_by}: {w.revoke_reason}
                    </span>
                  )}
                </td>
                <td className="ui-meta">
                  {w.approved_by}
                  <span className="block">{fmtDate(w.approved_at)}</span>
                </td>
                <td>
                  <span className="ui-badge"
                    style={{ background: 'var(--bg-hover)', color: s.tone }}>
                    {s.label}
                  </span>
                  {w.expires_at && !w.revoked_at && (
                    <span className="ui-meta block">until {fmtDate(w.expires_at)}</span>
                  )}
                </td>
                {canApprove && (
                  <td className="ui-cell-actions">
                    {!w.revoked_at && (
                      <Button size="sm" variant="ghost" icon={Undo2}
                        onClick={() => { setRevoking(w); setReason('') }}>
                        Revoke
                      </Button>
                    )}
                  </td>
                )}
              </tr>
            )
          })}
        </tbody>
      </table>

      <Modal
        open={Boolean(revoking)}
        onClose={() => { setRevoking(null); setReason('') }}
        size="sm"
        icon={Undo2}
        title="Revoke this waiver"
        description={revoking ? `${revoking.check_id} — ${revoking.object_label || 'every object'}` : undefined}
        footer={
          <>
            <Button variant="ghost" onClick={() => setRevoking(null)} disabled={busy}>
              Cancel
            </Button>
            <Button variant="dangerSolid" onClick={revoke} loading={busy}
              disabled={reason.trim().length < 5}>
              Revoke
            </Button>
          </>
        }
      >
        <div className="flex flex-col gap-3">
          <p className="m-0 text-[12.5px]" style={{ color: 'var(--text-secondary)' }}>
            The finding returns at the next run. The waiver is kept in the
            register with your name and reason against it — it is not deleted.
          </p>
          <TextField
            label="Why is it being withdrawn?"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="e.g. Replacement cancelled; the device stays in service."
          />
        </div>
      </Modal>
    </div>
  )
}

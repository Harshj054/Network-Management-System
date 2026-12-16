import { useEffect, useState } from 'react'
import api from '../../api'
import { Button, Modal, SelectField, TextField, friendlyError, useToast } from '../ui'
import { boundsFor, fmtInterval } from './polling'

const PRESETS = [10, 30, 60, 120, 300, 600, 900, 1800, 3600]

/**
 * Set how one thing is polled: inherit, a fixed interval, a schedule
 * profile, or not at all.
 *
 *   target   one setting: { scope_type, scope_id, component, target? }
 *   bulk     many devices or many interfaces: { device_ids, targets?, component }
 *   current  { mode, interval, profile_id, policy_id } from the caller's view
 */
export default function PolicyDialog({
  open, onClose, onSaved, title, subject, target, bulk, current, limits, profiles,
  canInherit = true,
}) {
  const toast = useToast()
  const component = (target || bulk)?.component
  const bounds = boundsFor(limits, component)
  const [mode, setMode] = useState('inherit')
  const [interval, setInterval_] = useState(300)
  const [custom, setCustom] = useState('')
  const [profileId, setProfileId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    /* Reset to what is saved now each time the dialog opens. */
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setMode(current?.mode || (canInherit ? 'inherit' : 'interval'))
    const iv = current?.interval ?? null
    setInterval_(iv && PRESETS.includes(iv) ? iv : iv ? 'custom' : 300)
    setCustom(iv && !PRESETS.includes(iv) ? String(iv) : '')
    setProfileId(current?.profile_id ? String(current.profile_id) : '')
    setError('')
  }, [open, current, canInherit])

  const presets = PRESETS.filter((p) => p >= bounds.minimum && p <= bounds.maximum)
  const seconds = interval === 'custom' ? Number(custom) : interval
  const noOff = component === 'availability'

  const save = async () => {
    setError('')
    if (mode === 'interval' && (!Number.isInteger(seconds)
        || seconds < bounds.minimum || seconds > bounds.maximum)) {
      setError(`Choose between ${fmtInterval(bounds.minimum)} and ${fmtInterval(bounds.maximum)}.`)
      return
    }
    if (mode === 'profile' && !profileId) {
      setError('Choose a schedule profile.')
      return
    }
    const setting = {
      interval_seconds: mode === 'interval' ? seconds : null,
      profile_id: mode === 'profile' ? Number(profileId) : null,
      enabled: mode !== 'off',
    }
    setBusy(true)
    try {
      if (bulk) {
        const r = await api.post('/polling/policies/bulk', {
          ...bulk, ...setting, reset: mode === 'inherit',
        })
        toast.success(`Polling updated (${r.data.changed} setting${r.data.changed === 1 ? '' : 's'}).`)
      } else if (mode === 'inherit') {
        if (current?.policy_id) await api.delete(`/polling/policies/${current.policy_id}`)
        toast.success('Back to the inherited setting.')
      } else {
        await api.post('/polling/policies', { ...target, ...setting })
        toast.success('Polling updated.')
      }
      onSaved?.()
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The setting could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  const choice = (key, label, help, disabled) => (
    <label className={`flex items-start gap-2 py-1.5 ${disabled ? 'opacity-50' : 'cursor-pointer'}`}>
      <input type="radio" name="poll-mode" checked={mode === key} disabled={disabled}
             onChange={() => setMode(key)} className="mt-1" />
      <span>
        <span className="text-sm" style={{ color: 'var(--text-primary)' }}>{label}</span>
        {help && <span className="block text-xs" style={{ color: 'var(--text-muted)' }}>{help}</span>}
      </span>
    </label>
  )

  return (
    <Modal
      open={open} onClose={onClose} title={title || 'Polling'} description={subject}
      footer={(
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" loading={busy} onClick={save}>Save</Button>
        </>
      )}
    >
      <div className="space-y-1">
        {canInherit && choice('inherit', 'Inherit',
          current?.inherited ? `Currently ${current.inherited}` : 'Use the setting from the level above')}
        {choice('interval', 'Fixed interval')}
        {mode === 'interval' && (
          <div className="pl-6 pb-2 flex flex-wrap items-end gap-2">
            <SelectField label="Every" value={String(interval)}
                         onChange={(e) => setInterval_(e.target.value === 'custom' ? 'custom' : Number(e.target.value))}>
              {presets.map((p) => <option key={p} value={p}>{fmtInterval(p)}</option>)}
              <option value="custom">Custom…</option>
            </SelectField>
            {interval === 'custom' && (
              <TextField label="Seconds" type="number" value={custom}
                         min={bounds.minimum} max={bounds.maximum}
                         onChange={(e) => setCustom(e.target.value)} style={{ width: 120 }} />
            )}
            <span className="text-xs pb-2" style={{ color: 'var(--text-muted)' }}>
              {fmtInterval(bounds.minimum)} – {fmtInterval(bounds.maximum)}
            </span>
          </div>
        )}
        {choice('profile', 'Schedule profile', 'Different intervals by time of day and weekday (IST)',
          profiles.length === 0)}
        {mode === 'profile' && (
          <div className="pl-6 pb-2">
            <SelectField label="Profile" value={profileId} onChange={(e) => setProfileId(e.target.value)}>
              <option value="">Choose…</option>
              {profiles.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
            </SelectField>
          </div>
        )}
        {choice('off', 'Do not poll', noOff
          ? 'Availability is always checked. Use a maintenance window to silence a device.'
          : 'No data is collected for this until it is switched back on', noOff)}
        {error && <p className="ui-error-text">{error}</p>}
      </div>
    </Modal>
  )
}


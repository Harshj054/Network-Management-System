import { useEffect, useState } from 'react'
import { BellOff, Gauge, Plus, Save, Undo2 } from 'lucide-react'
import api from '../../api'
import { Button, Callout, Modal, friendlyError, useToast } from '../ui'
import ProfileEditor from './ProfileEditor'
import { levelSummary, metricMeta } from './thresholds'

function Option({ value, choice, onChoose, title, children, icon: Icon }) {
  return (
    <label className="flex items-start gap-2.5 p-2.5 rounded-md cursor-pointer"
           style={{ border: `1px solid ${choice === value ? 'var(--accent)' : 'var(--border)'}`,
             background: choice === value ? 'var(--accent-dim)' : 'transparent' }}>
      <input type="radio" name="binding-choice" className="mt-1" checked={choice === value} onChange={() => onChoose(value)} />
      <span className="min-w-0">
        <span className="text-[13px] font-medium inline-flex items-center gap-1.5" style={{ color: 'var(--text-primary)' }}>
          {Icon && <Icon size={13} aria-hidden="true" />}{title}
        </span>
        {children && <span className="ui-meta block">{children}</span>}
      </span>
    </label>
  )
}

/**
 * Choose what one scope does for one metric: a profile, "Don't alarm", or
 * nothing of its own (inherit from the scope above).
 *
 * scope: { scope_type, scope_id, target, label }
 * own:   { id, mode, profile_id } of the binding this scope already has, or null
 * inherited: text describing what applies without a binding of its own
 */
export default function BindingDialog({ scope, metric, catalog, own, inherited, isAdmin, onClose, onSaved }) {
  const toast = useToast()
  const meta = metricMeta(catalog, metric)
  const [profiles, setProfiles] = useState(null)
  const [choice, setChoice] = useState(() => (own ? (own.mode === 'disable' ? 'disable' : String(own.profile_id)) : 'inherit'))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [creating, setCreating] = useState(false)

  const load = () => api.get('/thresholds/profiles', { params: { metric_name: metric } })
    .then((r) => setProfiles(r.data))
    .catch((e) => setError(friendlyError(e)))
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { load() }, [metric])

  const save = async () => {
    setError('')
    setBusy(true)
    try {
      if (choice === 'inherit') {
        if (own) await api.delete(`/thresholds/bindings/${own.id}`)
      } else {
        await api.post('/thresholds/bindings', {
          scope_type: scope.scope_type, scope_id: scope.scope_id ?? null, target: scope.target ?? null,
          metric_name: metric,
          mode: choice === 'disable' ? 'disable' : 'apply',
          profile_id: choice === 'disable' ? null : Number(choice),
        })
      }
      toast.success('Threshold updated', 'The poller applies it on its next cycle.')
      onSaved?.()
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The threshold could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <Modal
        open onClose={onClose} size="md" icon={Gauge}
        title={`${meta.label} — ${scope.label}`}
        description="What this scope does for this metric. Anything more specific (a device, an interface) still wins."
        footer={
          <>
            <Button variant="ghost" onClick={onClose}>Cancel</Button>
            <Button variant="primary" icon={Save} onClick={save} loading={busy} disabled={!profiles}>Save</Button>
          </>
        }
      >
        <div className="space-y-2">
          {error && <Callout tone="danger">{error}</Callout>}
          <Option choice={choice} onChoose={setChoice} value="inherit" title="Inherit" icon={Undo2}>{inherited || 'Whatever the scope above sets.'}</Option>
          {(profiles || []).map((p) => (
            <Option key={p.id} choice={choice} onChoose={setChoice} value={String(p.id)} title={p.name + (p.enabled ? '' : ' (switched off)')}>
              {levelSummary(p.levels, p.polarity, meta.unit)}
            </Option>
          ))}
          <Option choice={choice} onChoose={setChoice} value="disable" title="Don't alarm" icon={BellOff}>No alarms for this metric here, whatever is inherited.</Option>
          {profiles && profiles.length === 0 && (
            <p className="ui-meta">No profiles for {meta.label} yet.</p>
          )}
          {isAdmin && (
            <Button size="sm" variant="ghost" icon={Plus} onClick={() => setCreating(true)}>New profile for {meta.label}</Button>
          )}
        </div>
      </Modal>
      {creating && (
        <ProfileEditor
          catalog={catalog} fixedMetric={metric} onClose={() => setCreating(false)}
          onSaved={(p) => { load(); if (p?.id) setChoice(String(p.id)) }}
        />
      )}
    </>
  )
}

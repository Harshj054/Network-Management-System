import { useState } from 'react'
import { Save, Sigma } from 'lucide-react'
import api from '../../api'
import { Button, Callout, Modal, SelectField, Switch, TextField, friendlyError, useToast } from '../ui'
import { ScopeFields } from '../rules/shared'
import { scopeIdOut, useScopeOptions } from '../rules/constants'

/* Create or edit a dynamic (sigma) threshold profile (Task 4.2, RFP #7). */

const BLANK = {
  name: '', description: '', enabled: true, metric_name: '', scope_type: 'all', scope_id: '',
  target_pattern: '', method: 'hour_of_week', resolution: '1h', lookback_days: 14,
  evaluate_every_s: 300, polarity: 'rising', sigma_set: 3, sigma_reset: 2, min_samples: 6,
  min_stddev: 0, severity: 'warning',
}

export default function BaselineEditor({ profile, metrics = [], onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(() => (profile
    ? { ...BLANK, ...profile, description: profile.description || '', scope_id: profile.scope_id ?? '',
        target_pattern: profile.target_pattern || '' }
    : BLANK))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const opts = useScopeOptions(false)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))

  const save = async () => {
    setError('')
    if (!form.name.trim() || !form.metric_name.trim()) return setError('Name and metric are required.')
    if (Number(form.sigma_reset) > Number(form.sigma_set)) return setError('The reset point must be at or inside the set point (reset σ ≤ set σ).')
    if (!['all', 'critical'].includes(form.scope_type) && !form.scope_id) return setError(`Choose the ${form.scope_type}.`)
    const body = {
      name: form.name.trim(), description: form.description.trim() || null, enabled: form.enabled,
      metric_name: form.metric_name.trim(), scope_type: form.scope_type,
      scope_id: scopeIdOut(form.scope_type, form.scope_id), target_pattern: form.target_pattern.trim() || null,
      method: form.method, resolution: form.resolution, lookback_days: Number(form.lookback_days),
      evaluate_every_s: Number(form.evaluate_every_s), polarity: form.polarity,
      sigma_set: Number(form.sigma_set), sigma_reset: Number(form.sigma_reset),
      min_samples: Number(form.min_samples), min_stddev: Number(form.min_stddev), severity: form.severity,
    }
    setBusy(true)
    try {
      if (profile) await api.put(`/baselines/${profile.id}`, body)
      else await api.post('/baselines', body)
      toast.success(profile ? 'Profile saved' : 'Profile created', 'Baselines are (re)built on the next evaluation.')
      onSaved?.()
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The profile could not be saved.'))
    } finally { setBusy(false) }
  }

  return (
    <Modal open onClose={onClose} size="lg" icon={Sigma}
           title={profile ? `Edit “${profile.name}”` : 'New dynamic threshold'}
           description="Alarm when a metric leaves its usual range: mean ± k·σ learned from its own history."
           footer={<>
             <Button variant="ghost" onClick={onClose}>Cancel</Button>
             <Button variant="primary" icon={Save} onClick={save} loading={busy}>{profile ? 'Save' : 'Create'}</Button>
           </>}>
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-2 gap-3">
          <TextField label="Name" required value={form.name} maxLength={120} onChange={(e) => set('name', e.target.value)} />
          <TextField label="Description" value={form.description} onChange={(e) => set('description', e.target.value)} />
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <TextField label="Metric" required list="baseline-metrics" value={form.metric_name}
                       onChange={(e) => set('metric_name', e.target.value)} />
            <datalist id="baseline-metrics">{metrics.map((m) => <option key={m} value={m} />)}</datalist>
          </div>
          <TextField label="Object pattern" value={form.target_pattern} placeholder="Gi0/* or /var"
                     onChange={(e) => set('target_pattern', e.target.value)}
                     help="Glob on any label (interface, mount…). Empty: every series of the metric." />
        </div>
        <ScopeFields type={form.scope_type} id={form.scope_id} opts={opts}
                     types={['all', 'critical', 'group', 'branch', 'device']}
                     onChange={(t, id) => setForm((f) => ({ ...f, scope_type: t, scope_id: id }))} />
        <div className="grid grid-cols-4 gap-3">
          <SelectField label="Baseline" value={form.method} onChange={(e) => set('method', e.target.value)}
                       help="Per hour of the week (IST) follows daily and weekly cycles; rolling is one figure for all hours.">
            <option value="hour_of_week">Hour of week (IST)</option>
            <option value="rolling">Rolling</option>
          </SelectField>
          <SelectField label="Resolution" value={form.resolution} onChange={(e) => set('resolution', e.target.value)}
                       help="Bucket size of the history, and the span the current value is averaged over.">
            <option value="5m">5 minutes</option>
            <option value="1h">1 hour</option>
          </SelectField>
          <TextField label="Lookback (days)" type="number" min={1} max={90} value={form.lookback_days}
                     onChange={(e) => set('lookback_days', e.target.value)} help="History used. Hour-of-week needs weeks." />
          <SelectField label="Evaluate every" value={form.evaluate_every_s} onChange={(e) => set('evaluate_every_s', e.target.value)}
                       help="How often the current value is compared.">
            {[60, 300, 600, 900, 1800, 3600].map((s) => <option key={s} value={s}>{s / 60} min</option>)}
          </SelectField>
        </div>
        <div className="grid grid-cols-4 gap-3">
          <SelectField label="Polarity" value={form.polarity} onChange={(e) => set('polarity', e.target.value)}
                       help="Which side of the band counts.">
            <option value="rising">Above (rising)</option>
            <option value="falling">Below (falling)</option>
            <option value="both">Either side</option>
          </SelectField>
          <TextField label="Set at (σ)" type="number" step="0.1" min={0.1} max={10} value={form.sigma_set}
                     onChange={(e) => set('sigma_set', e.target.value)} help="Raise outside mean ± this many σ." />
          <TextField label="Reset at (σ)" type="number" step="0.1" min={0} max={10} value={form.sigma_reset}
                     onChange={(e) => set('sigma_reset', e.target.value)} help="Clear once back inside mean ± this (≤ set)." />
          <SelectField label="Severity" value={form.severity} onChange={(e) => set('severity', e.target.value)}>
            {['critical', 'major', 'minor', 'warning'].map((s) => <option key={s} value={s}>{s}</option>)}
          </SelectField>
        </div>
        <div className="grid grid-cols-4 gap-3">
          <TextField label="Minimum samples" type="number" min={2} value={form.min_samples}
                     onChange={(e) => set('min_samples', e.target.value)} help="Per slot, before it is trusted." />
          <TextField label="Minimum σ" type="number" step="any" min={0} value={form.min_stddev}
                     onChange={(e) => set('min_stddev', e.target.value)} help="Floor so a flat history does not alarm on every wobble." />
          <div className="pt-6"><Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" /></div>
        </div>
      </div>
    </Modal>
  )
}

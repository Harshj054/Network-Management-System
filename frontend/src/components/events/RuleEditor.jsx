import { useState } from 'react'
import { Filter, Save } from 'lucide-react'
import api from '../../api'
import { Button, Callout, Modal, SelectField, Switch, TextField, friendlyError, useToast } from '../ui'
import { KeyValueRows } from '../rules/shared'
import { CATEGORIES, fromRows, toRows } from '../rules/constants'

/* A classification rule (Task 4.3): first match by priority decides the
   severity, category and whether the event raises an alarm, is only
   recorded, or is dropped as noise. */

export default function ClassificationRuleEditor({ rule, sources, onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(() => ({
    name: rule?.name || '', enabled: rule?.enabled ?? true, priority: rule?.priority ?? 100,
    source_id: rule?.source_id ?? '', match_severities: (rule?.match_severities || []).join(', '),
    message_regex: rule?.message_regex || '', host_regex: rule?.host_regex || '',
    match_fields: toRows(rule?.match_fields), action: rule?.action || 'alarm',
    set_severity: rule?.set_severity || '', set_category: rule?.set_category || '', comment: rule?.comment || '',
  }))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the rule a name.')
    const body = {
      name: form.name.trim(), enabled: form.enabled, priority: Number(form.priority),
      source_id: form.source_id ? Number(form.source_id) : null,
      match_severities: form.match_severities.split(',').map((s) => s.trim()).filter(Boolean),
      message_regex: form.message_regex || null, host_regex: form.host_regex || null,
      match_fields: fromRows(form.match_fields), action: form.action,
      set_severity: form.set_severity || null, set_category: form.set_category || null,
      comment: form.comment.trim() || null,
    }
    if (!body.match_severities.length) body.match_severities = null
    setBusy(true)
    try {
      if (rule) await api.put(`/events/rules/${rule.id}`, body)
      else await api.post('/events/rules', body)
      toast.success(rule ? 'Rule saved' : 'Rule created')
      onSaved?.(); onClose()
    } catch (err) { setError(friendlyError(err, 'The rule could not be saved.')) } finally { setBusy(false) }
  }

  return (
    <Modal open onClose={onClose} size="lg" icon={Filter} title={rule ? `Edit “${rule.name}”` : 'New classification rule'}
           description="Every condition given must match. Rules are tried in priority order (lowest first); the first match wins."
           footer={<>
             <Button variant="ghost" onClick={onClose}>Cancel</Button>
             <Button variant="primary" icon={Save} onClick={save} loading={busy}>{rule ? 'Save' : 'Create'}</Button>
           </>}>
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-3 gap-3">
          <TextField label="Name" required value={form.name} onChange={(e) => set('name', e.target.value)} />
          <TextField label="Priority" type="number" min={0} value={form.priority} onChange={(e) => set('priority', e.target.value)} />
          <SelectField label="Source" value={form.source_id} onChange={(e) => set('source_id', e.target.value)}>
            <option value="">Any source</option>
            {sources.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </SelectField>
        </div>
        <div className="grid grid-cols-3 gap-3">
          <TextField label="Severities (as sent)" value={form.match_severities} placeholder="high, disaster"
                     onChange={(e) => set('match_severities', e.target.value)} help="Raw or normalised, comma-separated." />
          <TextField label="Message pattern (RE2)" value={form.message_regex} maxLength={200}
                     onChange={(e) => set('message_regex', e.target.value)} />
          <TextField label="Host pattern (RE2)" value={form.host_regex} maxLength={200}
                     onChange={(e) => set('host_regex', e.target.value)} />
        </div>
        <KeyValueRows label="Payload fields" rows={form.match_fields} onChange={(v) => set('match_fields', v)}
                      keyLabel="Field or JSONPath" valueLabel="Glob" keyPlaceholder="$.tags.env" valuePlaceholder="prod*" />
        <div className="grid grid-cols-3 gap-3">
          <SelectField label="Then" value={form.action} onChange={(e) => set('action', e.target.value)}>
            <option value="alarm">Raise an alarm</option>
            <option value="store">Record only</option>
            <option value="drop">Drop (noise)</option>
          </SelectField>
          <SelectField label="Set severity" value={form.set_severity} onChange={(e) => set('set_severity', e.target.value)}>
            <option value="">Keep the event's</option>
            {['critical', 'major', 'minor', 'warning', 'info'].map((s) => <option key={s} value={s}>{s}</option>)}
          </SelectField>
          <SelectField label="Set category" value={form.set_category} onChange={(e) => set('set_category', e.target.value)}>
            <option value="">Keep / guess</option>
            {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
          </SelectField>
        </div>
        <TextField label="Comment" value={form.comment} onChange={(e) => set('comment', e.target.value)} />
        <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />
      </div>
    </Modal>
  )
}

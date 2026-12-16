import { useCallback, useEffect, useState } from 'react'
import { Pencil } from 'lucide-react'
import api from '../../api'
import { Button, friendlyError, useToast } from '../ui'

/**
 * User-defined inventory fields (Task 6.1) on the device page: shown to
 * everyone, edited by operators and administrators. Rendered inside the
 * device facts card; hidden when no fields are defined.
 */
function display(def, v) {
  if (v === null || v === undefined || v === '') return null
  if (def.field_type === 'boolean') return v ? 'Yes' : 'No'
  return String(v)
}

function Input({ def, value, onChange }) {
  const common = { className: 'ui-input', 'aria-label': def.label }
  if (def.field_type === 'boolean') {
    return (
      <select className="ui-select" aria-label={def.label} value={value === true ? 'yes' : value === false ? 'no' : ''}
        onChange={(e) => onChange(e.target.value === '' ? null : e.target.value === 'yes')}>
        <option value="">—</option><option value="yes">Yes</option><option value="no">No</option>
      </select>
    )
  }
  if (def.field_type === 'choice') {
    return (
      <select className="ui-select" aria-label={def.label} value={value ?? ''} onChange={(e) => onChange(e.target.value || null)}>
        <option value="">—</option>
        {def.choices.map((c) => <option key={c} value={c}>{c}</option>)}
      </select>
    )
  }
  if (def.field_type === 'number') {
    return <input type="number" {...common} value={value ?? ''} onChange={(e) => onChange(e.target.value === '' ? null : e.target.value)} />
  }
  if (def.field_type === 'date') {
    return <input type="date" {...common} value={value ?? ''} onChange={(e) => onChange(e.target.value || null)} />
  }
  return <input type="text" maxLength={500} {...common} value={value ?? ''} onChange={(e) => onChange(e.target.value)} />
}

export default function CustomFieldsSection({ device, canEdit, onSaved }) {
  const toast = useToast()
  const [defs, setDefs] = useState(null)
  const [draft, setDraft] = useState(null)
  const [saving, setSaving] = useState(false)

  const load = useCallback(() => api.get('/inventory/fields').then((r) => setDefs(r.data)).catch(() => setDefs([])), [])
  useEffect(() => { load() }, [load])

  if (!defs || defs.length === 0) return null
  const values = device.custom_fields || {}

  const save = async () => {
    const changed = {}
    for (const d of defs) {
      const before = values[d.key] ?? null
      const after = draft[d.key] ?? null
      if (String(before ?? '') !== String(after ?? '')) changed[d.key] = after === '' ? null : after
    }
    if (Object.keys(changed).length === 0) { setDraft(null); return }
    setSaving(true)
    try {
      const res = await api.put(`/devices/${device.id}`, { custom_fields: changed })
      onSaved(res.data)
      setDraft(null)
      toast.success('Custom fields saved')
    } catch (err) {
      toast.error('Could not save custom fields', friendlyError(err, 'Please check the values.'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="mt-4 pt-4" style={{ borderTop: '1px solid var(--border)' }}>
      <div className="flex items-center justify-between mb-2.5">
        <p className="ui-eyebrow m-0">Custom fields</p>
        {canEdit && !draft && (
          <Button size="sm" variant="ghost" icon={Pencil} onClick={() => setDraft({ ...values })}>Edit</Button>
        )}
      </div>
      <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-2 items-baseline">
        {defs.map((d) => (
          <div key={d.key} className="contents">
            <dt className="ui-meta whitespace-nowrap">{d.label}</dt>
            <dd className="text-[12.5px] m-0 break-words" style={{ color: 'var(--text-primary)' }}>
              {draft
                ? <Input def={d} value={draft[d.key]} onChange={(v) => setDraft((x) => ({ ...x, [d.key]: v }))} />
                : (display(d, values[d.key]) ?? <span className="ui-meta">Not set</span>)}
            </dd>
          </div>
        ))}
      </dl>
      {draft && (
        <div className="flex items-center gap-2 mt-3">
          <Button size="sm" loading={saving} onClick={save}>Save</Button>
          <Button size="sm" variant="ghost" disabled={saving} onClick={() => setDraft(null)}>Cancel</Button>
        </div>
      )}
    </div>
  )
}

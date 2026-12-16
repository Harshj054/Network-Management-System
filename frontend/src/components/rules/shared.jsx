import { Plus, X } from 'lucide-react'
import { deviceName } from '../../utils/device'
import { Button, IconButton, SelectField, TextField } from '../ui'

import { SCOPE_LABEL } from './constants'

/* Shared bits for the Phase 4 editors: a scope picker and key/value rows. */

export function ScopeFields({ type, id, onChange, types, opts }) {
  const needsId = !['all', 'critical'].includes(type)
  const label = { group: 'Group', branch: 'Branch', device: 'Device', link_group: 'Link group' }[type]
  return (
    <div className="grid grid-cols-2 gap-3">
      <SelectField label="Applies to" value={type} onChange={(e) => onChange(e.target.value, '')}>
        {types.map((t) => <option key={t} value={t}>{SCOPE_LABEL[t]}</option>)}
      </SelectField>
      {needsId && (
        <SelectField label={label} required value={id ?? ''} onChange={(e) => onChange(type, e.target.value)}>
          <option value="">Choose…</option>
          {type === 'group' && opts.groups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
          {type === 'branch' && opts.branches.map((b) => <option key={b.id} value={b.id}>{b.group} › {b.name}</option>)}
          {type === 'device' && opts.devices.map((d) => <option key={d.id} value={d.id}>{deviceName(d)} ({d.ip_address})</option>)}
          {type === 'link_group' && opts.links.map((l) => <option key={l.id} value={l.id}>{l.name}</option>)}
        </SelectField>
      )}
    </div>
  )
}


/** Editable [{k, v}] rows. */
export function KeyValueRows({ label, rows, onChange, keyLabel = 'Key', valueLabel = 'Value', keyPlaceholder, valuePlaceholder, help }) {
  const set = (i, k, v) => onChange(rows.map((r, j) => (j === i ? { ...r, [k]: v } : r)))
  return (
    <div>
      <div className="flex items-center gap-2 mb-1.5">
        <span className="ui-label m-0">{label}</span>
        <Button size="sm" variant="ghost" icon={Plus} onClick={() => onChange([...rows, { k: '', v: '' }])}>Add</Button>
      </div>
      {rows.length === 0 ? <p className="ui-meta m-0">None.</p> : (
        <div className="space-y-2">
          {rows.map((r, i) => (
            <div key={i} className="grid gap-2 items-end" style={{ gridTemplateColumns: '1fr 1fr 32px' }}>
              <TextField label={i === 0 ? keyLabel : undefined} value={r.k} placeholder={keyPlaceholder}
                         onChange={(e) => set(i, 'k', e.target.value)} />
              <TextField label={i === 0 ? valueLabel : undefined} value={r.v} placeholder={valuePlaceholder}
                         onChange={(e) => set(i, 'v', e.target.value)} />
              <IconButton icon={X} label="Remove" onClick={() => onChange(rows.filter((_, j) => j !== i))} />
            </div>
          ))}
        </div>
      )}
      {help && <p className="ui-help m-0 mt-1">{help}</p>}
    </div>
  )
}


/** Toggle chips for a multi-select of short strings. */
export function ChipSelect({ label, options, value, onChange, help }) {
  const v = value || []
  return (
    <div>
      {label && <span className="ui-label">{label}</span>}
      <div className="flex flex-wrap gap-1">
        {options.map((o) => {
          const on = v.includes(o)
          return (
            <button key={o} type="button" aria-pressed={on} className="ui-badge"
                    onClick={() => onChange(on ? v.filter((x) => x !== o) : [...v, o])}
                    style={{ cursor: 'pointer', border: `1px solid ${on ? 'var(--accent)' : 'var(--border)'}`,
                             background: on ? 'var(--accent-dim)' : 'transparent',
                             color: on ? 'var(--accent-text)' : 'var(--text-secondary)' }}>
              {o}
            </button>
          )
        })}
      </div>
      {help && <p className="ui-help m-0 mt-1">{help}</p>}
    </div>
  )
}

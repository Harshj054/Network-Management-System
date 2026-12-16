import { useState } from 'react'
import { Inbox, Save } from 'lucide-react'
import api from '../../api'
import {
  Button, Callout, Modal, PasswordField, SelectField, Switch, TextField, friendlyError, useToast,
} from '../ui'
import { KeyValueRows } from '../rules/shared'
import { CATEGORIES, MAPPING_FIELDS, fromRows, toRows } from '../rules/constants'

/* Create or edit an event source (Task 4.3): pushed (API key) or polled. */


export default function SourceEditor({ source, onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(() => ({
    name: source?.name || '', description: source?.description || '', enabled: source?.enabled ?? true,
    kind: source?.kind || 'push', url: source?.url || '', auth_type: source?.auth_type || 'none',
    auth_username: source?.auth_username || '', auth_header: source?.auth_header || '', secret: '',
    clear_secret: false, poll_interval_s: source?.poll_interval_s ?? 300, items_path: source?.items_path || '',
    mapping: toRows(source?.mapping), default_category: source?.default_category || '',
    verify_tls: source?.verify_tls ?? true,
  }))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const poll = form.kind === 'poll'

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the source a name.')
    if (poll && !/^https?:\/\//.test(form.url)) return setError('A polled source needs an http:// or https:// URL.')
    const bad = form.mapping.find((r) => r.k && !MAPPING_FIELDS.includes(r.k.trim()))
    if (bad) return setError(`Unknown mapping field “${bad.k}”. Use: ${MAPPING_FIELDS.join(', ')}.`)
    const body = {
      name: form.name.trim(), description: form.description.trim() || null, enabled: form.enabled,
      kind: form.kind, url: poll ? form.url.trim() : null, auth_type: poll ? form.auth_type : 'none',
      auth_username: form.auth_username.trim() || null, auth_header: form.auth_header.trim() || null,
      secret: form.clear_secret ? '' : (form.secret || null),
      poll_interval_s: Number(form.poll_interval_s), items_path: form.items_path.trim() || null,
      mapping: fromRows(form.mapping), default_category: form.default_category || null,
      verify_tls: form.verify_tls,
    }
    setBusy(true)
    try {
      const r = source ? await api.put(`/events/sources/${source.id}`, body) : await api.post('/events/sources', body)
      toast.success(source ? 'Source saved' : 'Source created')
      onSaved?.(r.data)
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The source could not be saved.'))
    } finally { setBusy(false) }
  }

  return (
    <Modal open onClose={onClose} size="lg" icon={Inbox}
           title={source ? `Edit “${source.name}”` : 'New event source'}
           description="Pushed sources post to /api/events/ingest with their own API key; polled sources are fetched on a schedule."
           footer={<>
             <Button variant="ghost" onClick={onClose}>Cancel</Button>
             <Button variant="primary" icon={Save} onClick={save} loading={busy}>{source ? 'Save' : 'Create'}</Button>
           </>}>
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-2 gap-3">
          <TextField label="Name" required value={form.name} maxLength={120} onChange={(e) => set('name', e.target.value)} />
          <SelectField label="Kind" value={form.kind} disabled={Boolean(source)} onChange={(e) => set('kind', e.target.value)}
                       help={source ? 'Cannot change after creation.' : undefined}>
            <option value="push">Pushed to us (REST, API key)</option>
            <option value="poll">Polled from a third-party API</option>
          </SelectField>
        </div>
        <TextField label="Description" value={form.description} onChange={(e) => set('description', e.target.value)} />
        {poll && (
          <>
            <TextField label="URL" required value={form.url} placeholder="https://monitor.example.net/api/problems"
                       onChange={(e) => set('url', e.target.value)} />
            <div className="grid grid-cols-3 gap-3">
              <SelectField label="Authentication" value={form.auth_type} onChange={(e) => set('auth_type', e.target.value)}>
                <option value="none">None</option>
                <option value="bearer">Bearer token</option>
                <option value="basic">Basic (user + password)</option>
                <option value="header">Custom header</option>
              </SelectField>
              {form.auth_type === 'basic' && (
                <TextField label="Username" value={form.auth_username} onChange={(e) => set('auth_username', e.target.value)} />
              )}
              {form.auth_type === 'header' && (
                <TextField label="Header name" value={form.auth_header} placeholder="X-Auth-Token"
                           onChange={(e) => set('auth_header', e.target.value)} />
              )}
              {form.auth_type !== 'none' && (
                <PasswordField label="Secret" value={form.secret} autoComplete="new-password"
                               onChange={(e) => set('secret', e.target.value)}
                               help={source?.has_secret ? 'Stored (encrypted). Leave blank to keep it.' : 'Stored encrypted; never shown again.'} />
              )}
            </div>
            {source?.has_secret && (
              <Switch checked={form.clear_secret} onChange={(v) => set('clear_secret', v)} label="Remove the stored secret" />
            )}
            <div className="grid grid-cols-3 gap-3">
              <SelectField label="Poll every" value={form.poll_interval_s} onChange={(e) => set('poll_interval_s', e.target.value)}>
                {[30, 60, 120, 300, 600, 900, 1800, 3600].map((s) => <option key={s} value={s}>{s < 60 ? `${s} s` : `${s / 60} min`}</option>)}
              </SelectField>
              <TextField label="Items path" value={form.items_path} placeholder="$.result[*]"
                         onChange={(e) => set('items_path', e.target.value)} help="Where the list of events is. Empty: the whole response." />
              <div className="pt-6"><Switch checked={form.verify_tls} onChange={(v) => set('verify_tls', v)} label="Verify TLS certificate" /></div>
            </div>
          </>
        )}
        <KeyValueRows label="Field mapping (JSONPath)" rows={form.mapping} onChange={(v) => set('mapping', v)}
                      keyLabel="Field" valueLabel="Path or literal" keyPlaceholder="message" valuePlaceholder="$.summary"
                      help={`Fields: ${MAPPING_FIELDS.join(', ')}. Unmapped fields try common names (message, severity, host, id…). A value not starting with $ is a literal.`} />
        <div className="grid grid-cols-2 gap-3">
          <SelectField label="Default category" value={form.default_category} onChange={(e) => set('default_category', e.target.value)}
                       help="Used when neither the event nor a rule gives one; otherwise it is guessed from the text.">
            <option value="">Guess from the message</option>
            {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
          </SelectField>
          <div className="pt-6"><Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" /></div>
        </div>
      </div>
    </Modal>
  )
}

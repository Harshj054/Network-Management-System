import { useState } from 'react'
import { BellRing, Plus, Save, X } from 'lucide-react'
import api from '../../api'
import {
  Button, Callout, IconButton, Modal, SelectField, Switch, TextField, friendlyError, useToast,
} from '../ui'
import { KeyValueRows } from '../rules/shared'
import { fromRows, toRows } from '../rules/constants'

/* Create or edit a notification channel (Task 5.1). The secret (trap
   community, webhook auth header value) is write-only: left empty it keeps
   what is stored. */

function Variables({ variables }) {
  return (
    <details className="text-[12px]">
      <summary className="ui-meta" style={{ cursor: 'pointer' }}>Template variables</summary>
      <div className="grid grid-cols-2 gap-x-4 gap-y-0.5 mt-1.5">
        {Object.entries(variables || {}).map(([k, v]) => (
          <div key={k}><code>{`{${k}}`}</code> <span className="ui-meta">{v}</span></div>
        ))}
      </div>
    </details>
  )
}

const DEFAULTS = {
  popup: { title: '', text: '' },
  audio: { title: '', text: '' },
  script: { script: '', args: [], timeout_s: 30 },
  snmp_trap: { host: '', port: 162, enterprise_oid: '' },
  webhook: { url: '', method: 'POST', format: 'json', template: '', headers: {}, auth_header: '', verify_tls: true, timeout_s: 10 },
}

export default function ChannelEditor({ channel, registry, onClose, onSaved }) {
  const toast = useToast()
  const kinds = registry?.kinds || []
  const [kind, setKind] = useState(channel?.kind || 'popup')
  const [form, setForm] = useState(() => ({
    name: channel?.name || '', description: channel?.description || '', enabled: channel?.enabled ?? true,
  }))
  const [config, setConfig] = useState(() => ({ ...DEFAULTS[channel?.kind || 'popup'], ...(channel?.config || {}) }))
  const [headers, setHeaders] = useState(() => toRows(channel?.config?.headers))
  const [secret, setSecret] = useState('')
  const [clearSecret, setClearSecret] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const meta = kinds.find((k) => k.key === kind)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const setC = (k, v) => setConfig((c) => ({ ...c, [k]: v }))

  const changeKind = (k) => { setKind(k); setConfig({ ...DEFAULTS[k] }); setHeaders([]) }

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the channel a name.')
    let cfg = { ...config }
    if (kind === 'webhook') cfg = { ...cfg, headers: fromRows(headers), auth_header: cfg.auth_header || null, template: cfg.template || null }
    if (kind === 'script') cfg = { ...cfg, args: (cfg.args || []).filter((a) => a !== ''), timeout_s: Number(cfg.timeout_s) }
    if (kind === 'snmp_trap') cfg = { ...cfg, port: Number(cfg.port), enterprise_oid: cfg.enterprise_oid || null }
    if (kind === 'webhook') cfg.timeout_s = Number(cfg.timeout_s)
    const body = {
      name: form.name.trim(), description: form.description.trim() || null, kind, enabled: form.enabled, config: cfg,
      secret: clearSecret ? '' : (secret || null),
    }
    setBusy(true)
    try {
      if (channel) await api.put(`/notifications/channels/${channel.id}`, body)
      else await api.post('/notifications/channels', body)
      toast.success(channel ? 'Channel saved' : 'Channel created'); onSaved?.(); onClose()
    } catch (err) { setError(friendlyError(err)) } finally { setBusy(false) }
  }

  return (
    <Modal open onClose={onClose} size="lg" icon={BellRing} title={channel ? `Edit “${channel.name}”` : 'New channel'}
           description={meta?.note}
           footer={<><Button variant="ghost" onClick={onClose}>Cancel</Button>
             <Button variant="primary" icon={Save} loading={busy} onClick={save}>{channel ? 'Save' : 'Create'}</Button></>}>
      <div className="space-y-3">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-2 gap-3">
          <TextField label="Name" required value={form.name} onChange={(e) => set('name', e.target.value)} />
          <SelectField label="Kind" value={kind} disabled={Boolean(channel)} onChange={(e) => changeKind(e.target.value)}
                       help={channel ? 'A channel’s kind cannot change.' : undefined}>
            {kinds.map((k) => (
              <option key={k.key} value={k.key} disabled={!k.available}>
                {k.label}{k.available ? '' : ' — reserved: not implemented'}
              </option>
            ))}
          </SelectField>
        </div>
        <TextField label="Description" value={form.description} onChange={(e) => set('description', e.target.value)} />

        {(kind === 'popup' || kind === 'audio') && (
          <>
            <TextField label="Title" value={config.title} placeholder={registry?.default_title}
                       onChange={(e) => setC('title', e.target.value)} />
            <TextField label="Text" value={config.text} placeholder="{message}" onChange={(e) => setC('text', e.target.value)} />
            {kind === 'audio' && <p className="ui-help m-0">Each person hears their own sound and volume for the alarm’s severity (set under “My alert sounds”).</p>}
          </>
        )}

        {kind === 'script' && (
          <>
            {!(registry?.scripts || []).length && (
              <Callout tone="warning">
                No allow-listed scripts. Place an executable file in <code>{registry?.script_dir}</code> on the server; only files there can be run.
              </Callout>
            )}
            <div className="grid grid-cols-3 gap-3">
              <SelectField label="Script" required value={config.script} onChange={(e) => setC('script', e.target.value)} className="col-span-2">
                <option value="">Choose…</option>
                {(registry?.scripts || []).map((s) => <option key={s} value={s}>{s}</option>)}
              </SelectField>
              <TextField label="Timeout (s)" type="number" min={1} max={120} value={config.timeout_s}
                         onChange={(e) => setC('timeout_s', e.target.value)} />
            </div>
            <div>
              <span className="ui-label">Arguments</span>
              <div className="space-y-1.5">
                {(config.args || []).map((a, i) => (
                  <div key={i} className="flex gap-2">
                    <input className="ui-input font-mono flex-1" value={a} aria-label={`Argument ${i + 1}`}
                           onChange={(e) => setC('args', config.args.map((x, j) => (j === i ? e.target.value : x)))} />
                    <IconButton icon={X} label="Remove argument" onClick={() => setC('args', config.args.filter((_, j) => j !== i))} />
                  </div>
                ))}
              </div>
              <Button size="sm" className="mt-1.5" icon={Plus} onClick={() => setC('args', [...(config.args || []), ''])}>Add argument</Button>
              <p className="ui-help m-0 mt-1">Passed as separate arguments, never through a shell. Variables like <code>{'{severity}'}</code> are filled in; every variable is also set as an <code>NMS_…</code> environment variable.</p>
            </div>
          </>
        )}

        {kind === 'snmp_trap' && (
          <div className="grid grid-cols-3 gap-3">
            <TextField label="Trap receiver" required value={config.host} placeholder="10.0.0.5" onChange={(e) => setC('host', e.target.value)} />
            <TextField label="Port" type="number" min={1} max={65535} value={config.port} onChange={(e) => setC('port', e.target.value)} />
            <TextField label="Enterprise OID" value={config.enterprise_oid || ''} placeholder={registry?.enterprise_oid}
                       onChange={(e) => setC('enterprise_oid', e.target.value)} />
          </div>
        )}

        {kind === 'webhook' && (
          <>
            <div className="grid grid-cols-4 gap-3">
              <TextField label="URL" required value={config.url} placeholder="https://itsm.example/api/alarms"
                         onChange={(e) => setC('url', e.target.value)} className="col-span-2" />
              <SelectField label="Method" value={config.method} onChange={(e) => setC('method', e.target.value)}>
                <option>POST</option><option>PUT</option>
              </SelectField>
              <SelectField label="Format" value={config.format} onChange={(e) => setC('format', e.target.value)}>
                <option value="json">JSON</option><option value="xml">XML</option>
              </SelectField>
            </div>
            <div>
              <label className="ui-label" htmlFor="wh-template">Body template</label>
              <textarea id="wh-template" className="ui-input font-mono" rows={6} value={config.template || ''}
                        onChange={(e) => setC('template', e.target.value)}
                        placeholder={config.format === 'xml'
                          ? '<alarm><id>{alarm_id}</id><severity>{severity}</severity><text>{message}</text></alarm>'
                          : '{"id": "{alarm_id}", "severity": "{severity}", "text": "{message}"}'} />
              <p className="ui-help m-0">Leave empty for a standard document with every variable. Values are escaped for {config.format === 'xml' ? 'XML' : 'JSON strings'}.</p>
            </div>
            <KeyValueRows label="Extra headers" rows={headers} onChange={setHeaders} keyLabel="Header" valueLabel="Value" keyPlaceholder="X-Source" />
            <div className="grid grid-cols-3 gap-3">
              <TextField label="Auth header name" value={config.auth_header || ''} placeholder="Authorization"
                         onChange={(e) => setC('auth_header', e.target.value)} />
              <TextField label="Timeout (s)" type="number" min={1} max={30} value={config.timeout_s}
                         onChange={(e) => setC('timeout_s', e.target.value)} />
              <div className="flex items-end pb-2"><Switch checked={config.verify_tls} onChange={(v) => setC('verify_tls', v)} label="Verify TLS certificate" /></div>
            </div>
          </>
        )}

        {meta?.secret_label && (
          <div>
            <TextField label={meta.secret_label} type="password" autoComplete="new-password" value={secret} disabled={clearSecret}
                       placeholder={channel?.has_secret ? 'Stored — leave empty to keep' : (kind === 'snmp_trap' ? 'public' : '')}
                       onChange={(e) => setSecret(e.target.value)}
                       help="Write-only: it is encrypted and never shown again." />
            {channel?.has_secret && <Switch checked={clearSecret} onChange={setClearSecret} label="Clear the stored value" />}
          </div>
        )}

        {kind !== 'snmp_trap' && <Variables variables={registry?.variables} />}
        <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />
      </div>
    </Modal>
  )
}

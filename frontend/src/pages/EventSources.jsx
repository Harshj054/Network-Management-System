import { useCallback, useEffect, useState } from 'react'
import { Copy, Filter, FlaskConical, Inbox, KeyRound, Pencil, Play, Plus, Trash2 } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import api from '../api'
import { fmtIst } from '../components/polling/polling'
import SourceEditor from '../components/events/SourceEditor'
import ClassificationRuleEditor from '../components/events/RuleEditor'
import {
  ActionMenu, Button, Callout, Card, CardHeader, ConfirmDialog, EmptyState, ErrorState, Modal, PageHeader,
  SelectField, TableContainer, TableFooter, TableSkeleton, TableToolbar, Tabs, Tag, TextField, friendlyError, useToast,
} from '../components/ui'
import { CATEGORIES } from '../components/rules/constants'

/* Event sources, classification rules and a mapping tester (Task 4.3). */

function KeyShown({ shown, onClose }) {
  const toast = useToast()
  const origin = window.location.origin
  const curl = `curl -X POST ${origin}/api/events/ingest \\\n  -H "X-API-Key: ${shown.key}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"message":"Service down","severity":"major","host":"db-01"}'`
  const copy = (t) => navigator.clipboard?.writeText(t).then(() => toast.success('Copied'), () => {})
  return (
    <Modal open onClose={onClose} size="lg" icon={KeyRound} title={`API key for “${shown.name}”`}
           description="Shown once. Only its hash is stored; if it is lost, rotate it."
           footer={<Button variant="primary" onClick={onClose}>I have saved it</Button>}>
      <div className="space-y-3">
        <div className="flex items-center gap-2">
          <code className="ui-cell-mono flex-1 p-2 rounded" style={{ background: 'var(--bg-hover)', wordBreak: 'break-all' }}>{shown.key}</code>
          <Button icon={Copy} onClick={() => copy(shown.key)}>Copy</Button>
        </div>
        <p className="ui-label m-0">Example</p>
        <pre className="ui-cell-mono text-[11.5px] p-2 rounded" style={{ background: 'var(--bg-hover)', whiteSpace: 'pre-wrap', margin: 0 }}>{curl}</pre>
        <Button size="sm" icon={Copy} onClick={() => copy(curl)}>Copy example</Button>
        <p className="ui-help m-0">Send one event, a list, or {'{"events": [...]}'} (at most 500). <code>Authorization: Bearer &lt;key&gt;</code> works too.</p>
      </div>
    </Modal>
  )
}

function Sources({ sources, load, error }) {
  const toast = useToast()
  const [editing, setEditing] = useState(null)
  const [shown, setShown] = useState(null)
  const [confirm, setConfirm] = useState(null)
  const [busy, setBusy] = useState(false)

  const rotate = async (s) => {
    try {
      const r = await api.post(`/events/sources/${s.id}/rotate-key`)
      setShown({ name: s.name, key: r.data.api_key }); load()
    } catch (err) { toast.error('Unable to rotate the key', friendlyError(err)) }
  }
  const pollNow = async (s) => {
    try {
      const r = await api.post(`/events/sources/${s.id}/poll`)
      if (r.data.error) toast.error('Poll failed', r.data.error)
      else toast.success('Polled', `${r.data.received} received · ${r.data.alarmed} alarms · ${r.data.duplicates} already known`)
      load()
    } catch (err) { toast.error('Poll failed', friendlyError(err)) }
  }
  const remove = async () => {
    setBusy(true)
    try { await api.delete(`/events/sources/${confirm.id}`); toast.success('Source deleted'); setConfirm(null); load() } catch (err) {
      toast.error('Unable to delete', friendlyError(err))
    } finally { setBusy(false) }
  }

  return (
    <>
      <TableToolbar>
        <Button className="ml-auto" variant="primary" icon={Plus} onClick={() => setEditing('new')}>New source</Button>
      </TableToolbar>
      <TableContainer attached>
        {error ? <ErrorState description={error} onRetry={load} /> : !sources ? <TableSkeleton rows={3} columns={5} /> : (
          <table className="ui-table">
            <thead><tr><th>Source</th><th>Kind</th><th>Endpoint / key</th><th>Status</th><th>Events 24 h</th><th className="ui-cell-actions">Actions</th></tr></thead>
            <tbody>
              {sources.length === 0 ? (
                <tr><td colSpan={6} style={{ height: 'auto' }}>
                  <EmptyState icon={Inbox} title="No event sources" description="Add a pushed source for a tool that can call a webhook, or a polled one for an API we should fetch." />
                </td></tr>
              ) : sources.map((s) => (
                <tr key={s.id} style={{ opacity: s.enabled ? 1 : 0.6 }}>
                  <td className="ui-cell-primary">{s.name}<span className="ui-meta block">{s.description || ''}{!s.enabled && ' · disabled'}</span></td>
                  <td>{s.kind === 'push' ? <Tag tone="accent">Pushed</Tag> : <Tag>Polled · {s.poll_interval_s < 60 ? `${s.poll_interval_s} s` : `${Math.round(s.poll_interval_s / 60)} min`}</Tag>}</td>
                  <td className="ui-cell-mono text-[12px]" style={{ maxWidth: 320 }}>
                    {s.kind === 'push' ? `${s.api_key_prefix || ''}…` : <span className="truncate block" title={s.url}>{s.url}</span>}
                    {s.kind === 'poll' && <span className="ui-meta block">{s.auth_type}{s.has_secret ? ' · secret stored' : ''}</span>}
                  </td>
                  <td className="text-[12px]">
                    {s.kind === 'poll'
                      ? (s.last_status ? <Tag tone={s.last_status === 'ok' ? 'success' : 'danger'}>{s.last_status}</Tag> : <span className="ui-meta">not polled</span>)
                      : <span className="ui-meta">{s.last_event_at ? `last event ${fmtIst(s.last_event_at)}` : 'nothing received'}</span>}
                    {s.last_polled_at && <span className="ui-meta block">{fmtIst(s.last_polled_at)}</span>}
                    {s.last_error && <span className="block text-[11.5px]" style={{ color: 'var(--danger)' }} title={s.last_error}>{s.last_error.slice(0, 80)}</span>}
                  </td>
                  <td className="ui-num">{s.events_24h}</td>
                  <td className="ui-cell-actions">
                    <ActionMenu label={`Actions for ${s.name}`} items={[
                      { label: 'Edit', icon: Pencil, onSelect: () => setEditing(s) },
                      ...(s.kind === 'push' ? [{ label: 'Rotate API key', icon: KeyRound, onSelect: () => rotate(s) }] : []),
                      ...(s.kind === 'poll' ? [{ label: 'Poll now', icon: Play, onSelect: () => pollNow(s) }] : []),
                      { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setConfirm(s) },
                    ]} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {sources && <TableFooter left={`${sources.length} source${sources.length === 1 ? '' : 's'}`} />}
      </TableContainer>
      {editing && <SourceEditor source={editing === 'new' ? null : editing} onClose={() => setEditing(null)}
                                onSaved={(d) => { load(); if (d?.api_key) setShown({ name: d.name, key: d.api_key }) }} />}
      {shown && <KeyShown shown={shown} onClose={() => setShown(null)} />}
      <ConfirmDialog open={Boolean(confirm)} onClose={() => setConfirm(null)} onConfirm={remove} loading={busy}
                     title={`Delete “${confirm?.name}”?`} confirmLabel="Delete"
                     message="It stops accepting or fetching events. Events already received stay in the history under its name; its classification rules are deleted." />
    </>
  )
}

function ClassificationRules({ sources, testOpen, setTestOpen }) {
  const toast = useToast()
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)
  const [confirm, setConfirm] = useState(null)
  const [busy, setBusy] = useState(false)
  const load = useCallback(() => {
    api.get('/events/rules').then((r) => { setRows(r.data); setError(null) }).catch((e) => setError(friendlyError(e)))
  }, [])
  useEffect(() => { load() }, [load])
  const remove = async () => {
    setBusy(true)
    try { await api.delete(`/events/rules/${confirm.id}`); toast.success('Rule deleted'); setConfirm(null); load() } catch (err) {
      toast.error('Unable to delete', friendlyError(err))
    } finally { setBusy(false) }
  }
  const ACT = { alarm: { tone: 'danger', label: 'Alarm' }, store: { tone: 'neutral', label: 'Record' }, drop: { tone: 'neutral', label: 'Drop' } }
  return (
    <>
      <TableToolbar>
        <span className="ui-meta">First match by priority wins. With no match, warning and above raise an alarm; lower is recorded only.</span>
        <Button className="ml-auto" icon={FlaskConical} onClick={() => setTestOpen(true)}>Test mapping</Button>
        <Button variant="primary" icon={Plus} onClick={() => setEditing('new')}>New rule</Button>
      </TableToolbar>
      {/* Formerly its own tab: a sample payload is checked against a source's
          mapping and these rules, beside the rules it exercises. */}
      <Modal open={testOpen} onClose={() => setTestOpen(false)} placement="right" size="xl" title="Test mapping"
             description="Run a sample event through a source's field mapping and the classification rules">
        {testOpen && <MappingTester sources={sources.filter((s) => s.kind === 'poll' || Object.keys(s.mapping || {}).length)} />}
      </Modal>
      <TableContainer attached>
        {error ? <ErrorState description={error} onRetry={load} /> : !rows ? <TableSkeleton rows={3} columns={5} /> : (
          <table className="ui-table">
            <thead><tr><th style={{ width: 70 }}>Priority</th><th>Rule</th><th>Matches</th><th>Then</th><th>Sets</th><th className="ui-cell-actions">Actions</th></tr></thead>
            <tbody>
              {rows.length === 0 ? (
                <tr><td colSpan={6} style={{ height: 'auto' }}><EmptyState icon={Filter} title="No classification rules" description="Events are classified by their own severity and a guessed category." /></td></tr>
              ) : rows.map((r) => (
                <tr key={r.id} style={{ opacity: r.enabled ? 1 : 0.6 }}>
                  <td className="ui-num">{r.priority}</td>
                  <td className="ui-cell-primary">{r.name}<span className="ui-meta block">{r.source_name || 'Any source'}{!r.enabled && ' · disabled'}</span></td>
                  <td className="text-[12px] ui-cell-mono">
                    {[r.match_severities?.length && `severity ∈ {${r.match_severities.join(', ')}}`,
                      r.message_regex && `message ~ /${r.message_regex}/`, r.host_regex && `host ~ /${r.host_regex}/`,
                      ...Object.entries(r.match_fields || {}).map(([k, v]) => `${k} = ${v}`)].filter(Boolean).join(' · ') || 'everything'}
                  </td>
                  <td><Tag tone={ACT[r.action].tone}>{ACT[r.action].label}</Tag></td>
                  <td className="text-[12px]">{[r.set_severity, r.set_category].filter(Boolean).join(' · ') || '—'}</td>
                  <td className="ui-cell-actions">
                    <ActionMenu label={`Actions for ${r.name}`} items={[
                      { label: 'Edit', icon: Pencil, onSelect: () => setEditing(r) },
                      { label: 'Delete', icon: Trash2, danger: true, separatorBefore: true, onSelect: () => setConfirm(r) },
                    ]} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </TableContainer>
      {editing && <ClassificationRuleEditor rule={editing === 'new' ? null : editing} sources={sources}
                                            onClose={() => setEditing(null)} onSaved={load} />}
      <ConfirmDialog open={Boolean(confirm)} onClose={() => setConfirm(null)} onConfirm={remove} loading={busy}
                     title={`Delete “${confirm?.name}”?`} confirmLabel="Delete" message="Events stop being classified by it." />
    </>
  )
}

function MappingTester({ sources }) {
  const [sourceId, setSourceId] = useState('')
  const [sample, setSample] = useState('{\n  "result": [\n    {"id": "77", "summary": "Link down Gi0/2", "level": "high", "host": "10.0.0.1"}\n  ]\n}')
  const [itemsPath, setItemsPath] = useState('$.result[*]')
  const [mapping, setMapping] = useState('{"message": "$.summary", "severity": "$.level"}')
  const [category, setCategory] = useState('')
  const [out, setOut] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const pick = (id) => {
    setSourceId(id)
    const s = sources.find((x) => String(x.id) === String(id))
    if (s) {
      setItemsPath(s.items_path || '')
      setMapping(JSON.stringify(s.mapping || {}, null, 0))
      setCategory(s.default_category || '')
    }
  }
  const run = async () => {
    setError(''); setOut(null)
    let body
    try {
      body = { sample: JSON.parse(sample), items_path: itemsPath || null, mapping: mapping.trim() ? JSON.parse(mapping) : {},
        default_category: category || null, source_id: sourceId ? Number(sourceId) : null }
    } catch {
      setError('The sample and the mapping must be valid JSON.'); return
    }
    setBusy(true)
    try { setOut((await api.post('/events/test-mapping', body)).data) } catch (err) { setError(friendlyError(err)) } finally { setBusy(false) }
  }
  return (
    <Card className="p-5">
      <CardHeader title="Test a mapping" />
      <p className="ui-meta">Paste a sample response; see how each item would be read and classified. Nothing is stored.</p>
      <div className="grid grid-cols-2 gap-3 mt-3">
        <div>
          <span className="ui-label">Sample JSON</span>
          <textarea className="ui-input ui-cell-mono" style={{ height: 220, width: '100%', fontSize: 12 }} value={sample}
                    onChange={(e) => setSample(e.target.value)} />
        </div>
        <div className="space-y-3">
          <SelectField label="Use a source's settings" value={sourceId} onChange={(e) => pick(e.target.value)}>
            <option value="">—</option>
            {sources.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </SelectField>
          <TextField label="Items path" value={itemsPath} onChange={(e) => setItemsPath(e.target.value)} />
          <TextField label="Mapping (JSON)" value={mapping} onChange={(e) => setMapping(e.target.value)} />
          <SelectField label="Default category" value={category} onChange={(e) => setCategory(e.target.value)}>
            <option value="">Guess</option>
            {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
          </SelectField>
          <Button variant="primary" icon={FlaskConical} loading={busy} onClick={run}>Test</Button>
        </div>
      </div>
      {error && <Callout tone="danger" className="mt-3">{error}</Callout>}
      {out && (
        <div className="mt-3" style={{ overflow: 'auto' }}>
          <p className="ui-meta">{out.items} item{out.items === 1 ? '' : 's'} found{out.items > 50 ? ' (first 50 shown)' : ''}</p>
          <table className="ui-table">
            <thead><tr><th>Message</th><th>Severity</th><th>Category</th><th>Then</th><th>Status</th><th>Device</th><th>Fingerprint</th></tr></thead>
            <tbody>
              {out.results.map((r, i) => (
                <tr key={i}>
                  <td className="text-[12px]">{r.message}</td>
                  <td className="text-[12px]">{r.severity}{r.raw_severity ? ` (${r.raw_severity})` : ''}</td>
                  <td className="text-[12px]">{r.category}</td>
                  <td className="text-[12px]">{r.action}{r.rule_id ? ` · rule #${r.rule_id}` : ''}</td>
                  <td className="text-[12px]">{r.status}</td>
                  <td className="text-[12px]">{r.device_id ? `#${r.device_id}` : (r.host || r.ip || '—')}</td>
                  <td className="ui-cell-mono text-[11.5px]">{r.fingerprint}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  )
}

export default function EventSources() {
  const [params] = useSearchParams()
  // The "Test mapping" tab became a drawer in Classification; old ?tab=test links open it there.
  const [tab, setTab] = useState(() => (params.get('tab') === 'test' || params.get('tab') === 'rules' ? 'rules' : 'sources'))
  const [testOpen, setTestOpen] = useState(() => params.get('tab') === 'test')
  const [sources, setSources] = useState(null)
  const [error, setError] = useState(null)
  const load = useCallback(() => {
    api.get('/events/sources').then((r) => { setSources(r.data); setError(null) }).catch((e) => setError(friendlyError(e)))
  }, [])
  useEffect(() => { load() }, [load])
  return (
    <div className="anim-fade-up">
      <PageHeader title="Event sources" subtitle="Third-party tools that push events to the NMS, APIs it polls, and how events are classified" />
      <Tabs ariaLabel="Event configuration" value={tab} onChange={setTab} className="mb-4" items={[
        { key: 'sources', label: 'Sources', icon: Inbox },
        { key: 'rules', label: 'Classification', icon: Filter },
      ]} />
      {tab === 'sources' && <Sources sources={sources} load={load} error={error} />}
      {tab === 'rules' && <ClassificationRules sources={sources || []} testOpen={testOpen} setTestOpen={setTestOpen} />}
    </div>
  )
}

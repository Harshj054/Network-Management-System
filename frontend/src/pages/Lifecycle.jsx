import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { CalendarClock, CloudDownload, Download, Pencil, Plus, ShieldAlert, Trash2, Upload } from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import {
  Button, Card, CardHeader, Callout, ConfirmDialog, EmptyState, IconButton, MetricCard, Modal, PageHeader,
  SearchInput, SegmentedControl, SelectField, Tag, TableSkeleton, TextField, friendlyError, useToast,
} from '../components/ui'
import LifecycleBadge from '../components/lifecycle/LifecycleBadge'
import { LIFECYCLE_STATUS, fmtDay } from '../components/lifecycle/lifecycle'

const DATE_FIELDS = [
  ['announced', 'EoL announced'], ['end_of_sale', 'End of sale'], ['end_of_sw_maintenance', 'End of SW maintenance'],
  ['end_of_security', 'End of security fixes'], ['last_day_of_support', 'Last day of support'],
]
const BLANK = {
  product_id: '', match_type: 'exact', vendor: '', description: '', announced: '', end_of_sale: '',
  end_of_sw_maintenance: '', end_of_security: '', last_day_of_support: '', replacement: '', url: '', notes: '',
}
const STATUS_FILTER = [
  { key: '', label: 'All' },
  ...['end_of_support', 'end_of_sale', 'announced', 'supported'].map((k) => ({ key: k, label: LIFECYCLE_STATUS[k].label })),
]

function RecordModal({ initial, onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(() => {
    const f = { ...BLANK }
    Object.keys(BLANK).forEach((k) => { if (initial?.[k] !== null && initial?.[k] !== undefined) f[k] = String(initial[k]) })
    return f
  })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))

  const save = async () => {
    setSaving(true)
    setError(null)
    const body = Object.fromEntries(Object.entries(form).map(([k, v]) => [k, v.trim() === '' ? null : v.trim()]))
    body.match_type = form.match_type
    try {
      if (initial?.id) await api.put(`/lifecycle/records/${initial.id}`, body)
      else await api.post('/lifecycle/records', body)
      toast.success('Lifecycle record saved')
      onSaved()
    } catch (err) {
      setError(friendlyError(err, 'Could not save the record'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal open onClose={onClose} size="lg" title={initial?.id ? `Edit ${initial.product_id}` : 'Add a lifecycle record'}
      footer={(<><Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={saving} disabled={!form.product_id.trim()} onClick={save}>Save</Button></>)}>
      <div className="space-y-3">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <TextField className="sm:col-span-2" label="Product ID" required value={form.product_id}
            onChange={(e) => set('product_id', e.target.value)} help="Matched against device and module models, case-insensitively." />
          <SelectField label="Match" value={form.match_type} onChange={(e) => set('match_type', e.target.value)}>
            <option value="exact">Exact</option>
            <option value="prefix">Prefix (model family)</option>
          </SelectField>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <TextField label="Vendor" value={form.vendor} onChange={(e) => set('vendor', e.target.value)} />
          <TextField label="Replacement" value={form.replacement} onChange={(e) => set('replacement', e.target.value)} />
        </div>
        <TextField label="Description" value={form.description} onChange={(e) => set('description', e.target.value)} />
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          {DATE_FIELDS.map(([k, label]) => (
            <TextField key={k} label={label} type="date" value={form[k]} onChange={(e) => set(k, e.target.value)} />
          ))}
        </div>
        <TextField label="Bulletin URL" value={form.url} placeholder="https://" onChange={(e) => set('url', e.target.value)} />
        <TextField label="Notes" value={form.notes} onChange={(e) => set('notes', e.target.value)} />
      </div>
    </Modal>
  )
}

function ImportModal({ onClose, onDone }) {
  const toast = useToast()
  const [file, setFile] = useState(null)
  const [preview, setPreview] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  const send = async (dryRun) => {
    setBusy(true)
    setError(null)
    const fd = new FormData()
    fd.append('file', file)
    try {
      const r = await api.post('/lifecycle/import', fd, { params: { dry_run: dryRun } })
      if (dryRun) setPreview(r.data)
      else {
        toast.success(`Imported: ${r.data.created} created, ${r.data.updated} updated, ${r.data.rejected} rejected`)
        onDone()
      }
    } catch (err) {
      setError(friendlyError(err, 'Could not read the file'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open onClose={onClose} size="lg" title="Import lifecycle dates from CSV"
      description="Rows are matched on product ID; existing records are updated. Check the file first, then import."
      footer={(<><Button onClick={onClose}>Cancel</Button>
        <Button disabled={!file} loading={busy && !preview} onClick={() => send(true)}>Check file</Button>
        <Button variant="primary" disabled={!preview || !preview.valid} loading={busy && Boolean(preview)}
          onClick={() => send(false)}>Import {preview?.valid ?? ''} rows</Button></>)}>
      <div className="space-y-3">
        <input type="file" accept=".csv,text/csv" onChange={(e) => { setFile(e.target.files?.[0] || null); setPreview(null) }} />
        {error && <Callout tone="danger">{error}</Callout>}
        {preview && (
          <>
            <p className="ui-meta">{preview.valid} valid rows · {preview.errors.length} rejected</p>
            {preview.errors.length > 0 && (
              <Callout tone="warning">
                <ul className="text-[12px]">
                  {preview.errors.slice(0, 30).map((e) => <li key={`${e.line}-${e.error}`}>Line {e.line}: {e.error}</li>)}
                </ul>
              </Callout>
            )}
            {preview.preview.length > 0 && (
              <div className="overflow-x-auto">
                <table className="ui-table w-full">
                  <thead><tr><th>Product ID</th><th>Match</th><th>Vendor</th><th>End of sale</th><th>Last day of support</th><th>Replacement</th></tr></thead>
                  <tbody>
                    {preview.preview.map((r) => (
                      <tr key={r.product_id}>
                        <td className="font-mono text-[12px]">{r.product_id}</td><td>{r.match_type}</td><td>{r.vendor || '—'}</td>
                        <td>{fmtDay(r.end_of_sale)}</td><td>{fmtDay(r.last_day_of_support)}</td><td>{r.replacement || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>
    </Modal>
  )
}

function EoxModal({ onClose, onDone }) {
  const [creds, setCreds] = useState(null)
  const [cred, setCred] = useState('')
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    api.get('/credentials').then((r) => setCreds(r.data.filter((c) => c.type === 'cisco_eox'))).catch(() => setCreds([]))
  }, [])
  const run = async () => {
    setBusy(true)
    setError(null)
    try {
      const r = await api.post('/lifecycle/eox-sync', { credential_id: Number(cred) })
      setResult(r.data)
      onDone()
    } catch (err) {
      setError(friendlyError(err, 'The Cisco EoX lookup failed'))
    } finally {
      setBusy(false)
    }
  }
  return (
    <Modal open onClose={onClose} title="Sync from Cisco EoX"
      description="Looks up every Cisco device and module model in the inventory against Cisco's EoX API and stores the dates."
      footer={(<><Button onClick={onClose}>Close</Button>
        <Button variant="primary" disabled={!cred} loading={busy} onClick={run}>Sync now</Button></>)}>
      <div className="space-y-3">
        <SelectField label="Cisco EoX credential" value={cred} onChange={(e) => setCred(e.target.value)}
          help={creds && !creds.length ? 'Add a credential of type “Cisco EoX API” (client ID and secret) on the Credentials page.' : undefined}>
          <option value="">Choose…</option>
          {(creds || []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </SelectField>
        {error && <Callout tone="danger">{error}</Callout>}
        {result && (
          <Callout tone="success">
            {result.product_ids} product IDs looked up: {result.created} created, {result.updated} updated
            {result.not_found?.length ? `, ${result.not_found.length} unknown to Cisco (${result.not_found.slice(0, 8).join(', ')}${result.not_found.length > 8 ? '…' : ''})` : ''}.
          </Callout>
        )}
      </div>
    </Modal>
  )
}

/** End-of-life and end-of-sale tracking (Task 8.4). */
export default function Lifecycle() {
  const { user } = useAuth()
  const toast = useToast()
  const isAdmin = user?.role === 'admin'
  const [summary, setSummary] = useState(null)
  const [records, setRecords] = useState(null)
  const [devices, setDevices] = useState(null)
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('')
  const [devStatus, setDevStatus] = useState('')
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const [importing, setImporting] = useState(false)
  const [eox, setEox] = useState(false)

  const load = useCallback(async () => {
    try {
      const [s, r, d] = await Promise.all([
        api.get('/lifecycle/summary'),
        api.get('/lifecycle/records', { params: { q: q || undefined, status: status || undefined } }),
        api.get('/lifecycle/devices', { params: { status: devStatus || undefined } }),
      ])
      setSummary(s.data)
      setRecords(r.data)
      setDevices(d.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Could not load lifecycle data'))
    }
  }, [q, status, devStatus])
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const template = async () => {
    try {
      const r = await api.get('/lifecycle/template.csv', { responseType: 'blob' })
      const url = URL.createObjectURL(r.data)
      const a = document.createElement('a')
      a.href = url
      a.download = 'lifecycle-template.csv'
      a.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      toast.error('Could not download the template', friendlyError(err))
    }
  }

  const remove = async () => {
    try {
      await api.delete(`/lifecycle/records/${deleting.id}`)
      setDeleting(null)
      load()
    } catch (err) {
      toast.error('Could not delete the record', friendlyError(err))
    }
  }

  const by = summary?.by_status || {}
  return (
    <div className="space-y-4">
      <PageHeader
        title="Hardware lifecycle"
        subtitle="End-of-sale and end-of-support dates for device and module models, matched against the inventory."
        actions={(<>
          <Button icon={Download} onClick={template}>CSV template</Button>
          {isAdmin && <Button icon={Upload} onClick={() => setImporting(true)}>Import CSV</Button>}
          {isAdmin && <Button icon={CloudDownload} onClick={() => setEox(true)}>Cisco EoX sync</Button>}
          {isAdmin && <Button variant="primary" icon={Plus} onClick={() => setEditing({})}>Add record</Button>}
        </>)}
      />
      {error && <Callout tone="danger">{error}</Callout>}
      {summary && (
        <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))' }}>
          <MetricCard label="Past end of support" value={by.end_of_support || 0} icon={ShieldAlert}
            valueColor={by.end_of_support ? 'var(--danger)' : undefined} onClick={() => setDevStatus('end_of_support')} />
          <MetricCard label="Past end of sale" value={by.end_of_sale || 0} icon={CalendarClock}
            valueColor={by.end_of_sale ? 'var(--warning)' : undefined} onClick={() => setDevStatus('end_of_sale')} />
          <MetricCard label="EoL announced" value={by.announced || 0} icon={CalendarClock} onClick={() => setDevStatus('announced')} />
          <MetricCard label="Support ends ≤ 365 days" value={summary.eol_within?.[365] ?? 0}
            sub={`≤ 90 d: ${summary.eol_within?.[90] ?? 0} · ≤ 180 d: ${summary.eol_within?.[180] ?? 0}`} icon={CalendarClock} />
          <MetricCard label="Devices with a record" value={`${summary.with_record} / ${summary.devices}`}
            sub={`${summary.records} records · ${summary.without_record} devices unmatched`} icon={CalendarClock} />
        </div>
      )}

      <Card className="p-5">
        <CardHeader title="Devices by lifecycle status"
          action={<SegmentedControl items={STATUS_FILTER} value={devStatus} onChange={setDevStatus} ariaLabel="Device status" />} />
        {!devices && !error && <TableSkeleton rows={4} />}
        {devices && devices.length === 0 && <EmptyState icon={CalendarClock} title="No devices" description="No device in scope matches a lifecycle record with this status." />}
        {devices && devices.length > 0 && (
          <div className="overflow-x-auto mt-3" style={{ maxHeight: 420 }}>
            <table className="ui-table w-full">
              <thead><tr><th>Device</th><th>Model</th><th>Serial</th><th>Location</th><th>Status</th>
                <th>End of sale</th><th>Last day of support</th><th>Replacement</th></tr></thead>
              <tbody>
                {devices.map((d) => (
                  <tr key={d.device_id}>
                    <td><Link to={`/inventory/${d.device_id}?tab=hardware`} style={{ color: 'var(--accent-text)' }}>{d.device}</Link>
                      <div className="ui-meta font-mono text-[11px]">{d.ip_address}</div></td>
                    <td className="font-mono text-[12px]">{d.model}</td>
                    <td className="font-mono text-[12px]">{d.serial_number || '—'}</td>
                    <td className="text-[12px]">{d.location || '—'}</td>
                    <td><LifecycleBadge status={d.status} /></td>
                    <td>{fmtDay(d.end_of_sale)}</td>
                    <td>{fmtDay(d.last_day_of_support)}</td>
                    <td className="font-mono text-[12px]">{d.replacement || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card className="p-5">
        <CardHeader title="Lifecycle records"
          action={(
            <div className="flex items-center gap-2">
              <SegmentedControl items={STATUS_FILTER} value={status} onChange={setStatus} ariaLabel="Record status" />
              <div style={{ width: 220 }}><SearchInput value={q} onChange={setQ} placeholder="Product, vendor" /></div>
            </div>
          )} />
        {!records && !error && <TableSkeleton rows={5} />}
        {records && records.length === 0 && (
          <EmptyState icon={CalendarClock} title="No lifecycle records"
            description={isAdmin ? 'Add records by hand, import a CSV, or sync Cisco models from the EoX API.' : 'An administrator has not added any yet.'} />
        )}
        {records && records.length > 0 && (
          <div className="overflow-x-auto mt-3">
            <table className="ui-table w-full">
              <thead><tr><th>Product ID</th><th>Vendor</th><th>Description</th><th>Status</th><th>Announced</th>
                <th>End of sale</th><th>End of security</th><th>Last day of support</th><th>Replacement</th>
                <th>Source</th><th className="text-right">Devices</th>{isAdmin && <th />}</tr></thead>
              <tbody>
                {records.map((r) => (
                  <tr key={r.id}>
                    <td className="font-mono text-[12px]">{r.product_id}{r.match_type === 'prefix' && <Tag className="ml-1">prefix</Tag>}</td>
                    <td>{r.vendor || '—'}</td>
                    <td className="text-[12px]">{r.url ? <a href={r.url} target="_blank" rel="noreferrer" style={{ color: 'var(--accent-text)' }}>{r.description || 'Bulletin'}</a> : (r.description || '—')}</td>
                    <td><LifecycleBadge status={r.status} /></td>
                    <td>{fmtDay(r.announced)}</td>
                    <td>{fmtDay(r.end_of_sale)}</td>
                    <td>{fmtDay(r.end_of_security)}</td>
                    <td>{fmtDay(r.last_day_of_support)}</td>
                    <td className="font-mono text-[12px]">{r.replacement || '—'}</td>
                    <td><Tag>{r.source || 'manual'}</Tag></td>
                    <td className="text-right ui-num">{r.devices ?? 0}</td>
                    {isAdmin && (
                      <td className="text-right whitespace-nowrap">
                        <IconButton icon={Pencil} label="Edit" onClick={() => setEditing(r)} />
                        <IconButton icon={Trash2} label="Delete" onClick={() => setDeleting(r)} />
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {editing && <RecordModal initial={editing} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); load() }} />}
      {importing && <ImportModal onClose={() => setImporting(false)} onDone={() => { setImporting(false); load() }} />}
      {eox && <EoxModal onClose={() => setEox(false)} onDone={load} />}
      <ConfirmDialog open={Boolean(deleting)} onClose={() => setDeleting(null)} onConfirm={remove}
        title="Delete this lifecycle record?" confirmLabel="Delete"
        message={deleting ? `${deleting.product_id} will no longer mark ${deleting.devices || 0} device(s).` : ''} />
    </div>
  )
}

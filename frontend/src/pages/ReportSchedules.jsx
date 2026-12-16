import { useCallback, useEffect, useState } from 'react'
import {
  CalendarClock, CalendarRange, FolderOutput, History, KeyRound, Pencil, Play, Plus, Plug, Trash2,
} from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import {
  ActionMenu, Button, Callout, Checkbox, ConfirmDialog, EmptyState, ErrorState, Modal,
  SelectField, TableContainer, TableSkeleton, Tag, TextField, friendlyError, useToast,
} from '../components/ui'

const KINDS = [
  { value: 'daily_summary', label: 'Daily infrastructure summary' },
  { value: 'estate', label: 'Device estate' },
  { value: 'combined', label: 'Compliance and activity' },
  { value: 'compliance', label: 'Compliance only' },
  { value: 'activity', label: 'Audit activity only' },
]
const KIND_LABEL = Object.fromEntries(KINDS.map((k) => [k.value, k.label]))
const FORMATS = ['pdf', 'xlsx', 'csv', 'xml']
const PERIODS = [
  { value: 'previous_day', label: 'Previous day (IST)' },
  { value: 'last_24h', label: 'Last 24 hours' },
  { value: 'previous_week', label: 'Previous week (Mon–Sun, IST)' },
  { value: 'last_7d', label: 'Last 7 days' },
  { value: 'previous_month', label: 'Previous calendar month' },
  { value: 'last_30d', label: 'Last 30 days' },
]
const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
const SECTION_LABEL = {
  daily_overview: 'Overview', daily_availability: 'Availability', daily_alarms: 'Alarms',
  daily_utilisation: 'Utilisation', daily_changes: 'Changes', daily_lifecycle: 'Lifecycle (EoL / EoS)',
  attestation: 'Audit trail attestation', summary: 'Executive summary', compliance: 'Compliance posture',
  findings: 'Findings by check', waivers: 'Accepted risks', activity: 'Activity statistics',
  privileged: 'Privileged actions', devices: 'Device roster',
}
const STATUS_TONE = { ok: 'success', delivered: 'success', failed: 'danger', partial: 'warning', removed: 'neutral' }

const detail = (e) => {
  const d = e?.response?.data?.detail
  return Array.isArray(d) ? d.map((x) => x.msg?.replace(/^Value error, /, '')).join('; ') : d || friendlyError(e)
}
const ist = (s) => (s ? new Date(s).toLocaleString('en-IN', { timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short',
  year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }) + ' IST' : '—')
const fmtBytes = (n) => (n == null ? '' : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`)

function freqText(s) {
  if (s.frequency === 'cron') return `cron ${s.cron}`
  if (s.frequency === 'weekly') return `Every ${WEEKDAYS[s.weekday] || '?'} at ${s.time_of_day}`
  if (s.frequency === 'monthly') return `Monthly on day ${s.day_of_month} at ${s.time_of_day}`
  return `Daily at ${s.time_of_day}`
}

/* ── delivery targets ───────────────────────────────────────────────── */

function TargetForm({ initial, kinds, roots, creds, onClose, onSaved }) {
  const toast = useToast()
  const [f, setF] = useState(() => ({ name: '', kind: 'local', path: '', host: '', port: 22, credential_id: '',
    host_key_sha256: '', enabled: true, ...(initial || {}) }))
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }))
  const sftp = f.kind === 'sftp'

  const submit = async () => {
    setBusy(true)
    try {
      const body = { name: f.name.trim(), kind: f.kind, path: f.path || null, enabled: f.enabled }
      if (sftp) Object.assign(body, { host: f.host.trim(), port: Number(f.port) || 22,
        credential_id: f.credential_id ? Number(f.credential_id) : null,
        host_key_sha256: f.host_key_sha256?.trim() || null })
      if (initial?.id) await api.put(`/report-targets/${initial.id}`, body)
      else await api.post('/report-targets', body)
      toast.success('Delivery target saved')
      onSaved()
    } catch (e) { toast.error('Could not save the target', detail(e)) } finally { setBusy(false) }
  }

  return (
    <Modal open onClose={onClose} size="lg" icon={FolderOutput} title={initial?.id ? 'Edit delivery target' : 'New delivery target'}
      footer={<>
        <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={!f.name.trim()}>Save</Button>
      </>}>
      <div className="flex flex-col gap-3">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <TextField label="Name" required maxLength={120} value={f.name} onChange={(e) => set('name', e.target.value)} />
          <SelectField label="Kind" value={f.kind} onChange={(e) => set('kind', e.target.value)}>
            {kinds.map((k) => (
              <option key={k.key} value={k.key} disabled={!k.available}>
                {k.label}{k.available ? '' : ' — Reserved — later phase'}
              </option>
            ))}
          </SelectField>
        </div>
        {sftp ? <>
          <div className="grid grid-cols-3 gap-3">
            <div className="col-span-2"><TextField label="Host" required value={f.host || ''} onChange={(e) => set('host', e.target.value)} /></div>
            <TextField label="Port" type="number" min={1} max={65535} value={f.port ?? 22} onChange={(e) => set('port', e.target.value)} />
          </div>
          <TextField label="Remote folder" value={f.path || ''} placeholder="." onChange={(e) => set('path', e.target.value)} />
          <SelectField label="SSH credential" required value={f.credential_id ?? ''} onChange={(e) => set('credential_id', e.target.value)}
            help={creds.length ? undefined : 'No SSH credentials found — add one under Credentials.'}>
            <option value="">Choose…</option>
            {creds.map((c) => <option key={c.id} value={c.id}>{c.name}{c.username ? ` (${c.username})` : ''}</option>)}
          </SelectField>
          <TextField label="Pinned host key" value={f.host_key_sha256 || ''} placeholder="SHA256:…"
            help="Leave blank, save, then use Test to read the server's key and pin it. Uploads are refused if the key changes."
            onChange={(e) => set('host_key_sha256', e.target.value)} />
        </> : (
          <TextField label="Folder" required value={f.path || ''} onChange={(e) => set('path', e.target.value)}
            help={roots.length ? `Must be inside: ${roots.join(', ')}` : 'An absolute folder path on the NMS server.'} />
        )}
        <Checkbox label="Enabled" checked={f.enabled} onChange={(e) => set('enabled', e.target.checked)} />
      </div>
    </Modal>
  )
}

function Targets({ canWrite, targets, reload, creds }) {
  const toast = useToast()
  const [meta, setMeta] = useState({ kinds: [], allowed_roots: [] })
  const [editing, setEditing] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const [testing, setTesting] = useState(null)
  const [seenKey, setSeenKey] = useState(null)   // {target, key}

  useEffect(() => { api.get('/report-targets/kinds').then((r) => setMeta(r.data)).catch(() => {}) }, [])
  const credName = (id) => creds.find((c) => c.id === id)?.name || (id ? `#${id}` : '—')

  const test = async (t) => {
    setTesting(t.id)
    try {
      const r = await api.post(`/report-targets/${t.id}/test`)
      if (r.data.ok) toast.success('Target works', r.data.wrote ? `Wrote ${r.data.wrote}` : undefined)
      else toast.error('Test failed', r.data.error)
      if (r.data.host_key_sha256 && r.data.host_key_sha256 !== t.host_key_sha256) setSeenKey({ target: t, key: r.data.host_key_sha256 })
      reload()
    } catch (e) { toast.error('Test failed', detail(e)) } finally { setTesting(null) }
  }
  const pin = async () => {
    const t = seenKey.target
    try {
      await api.put(`/report-targets/${t.id}`, { name: t.name, kind: t.kind, path: t.path, host: t.host, port: t.port,
        credential_id: t.credential_id, host_key_sha256: seenKey.key, enabled: t.enabled })
      toast.success('Host key pinned')
      setSeenKey(null)
      reload()
    } catch (e) { toast.error('Could not pin the key', detail(e)) }
  }
  const remove = async () => {
    try {
      await api.delete(`/report-targets/${deleting.id}`)
      toast.success('Target deleted')
      setDeleting(null)
      reload()
    } catch (e) { toast.error('Could not delete', detail(e)) }
  }

  return (
    <>
      <div className="flex items-start gap-3 mb-3">
        <p className="ui-help m-0 flex-1">
          Where scheduled reports are written. Local and share folders must be inside an allowed root
          {meta.allowed_roots?.length ? <>: <code>{meta.allowed_roots.join(', ')}</code></> : ''}.
          Email delivery is reserved for a later phase.
        </p>
        {canWrite && <Button variant="primary" icon={Plus} onClick={() => setEditing({})}>New target</Button>}
      </div>
      {targets.length === 0 ? <EmptyState icon={FolderOutput} title="No delivery targets" description="Reports can still be scheduled; they stay in the Reports list without being copied anywhere." /> : (
        <TableContainer>
          <table className="ui-table w-full">
            <thead><tr><th>Name</th><th>Kind</th><th>Destination</th><th>Last test</th><th aria-label="Actions" /></tr></thead>
            <tbody>
              {targets.map((t) => (
                <tr key={t.id}>
                  <td className="font-medium">{t.name} {!t.enabled && <Tag>Disabled</Tag>}</td>
                  <td>{meta.kinds.find((k) => k.key === t.kind)?.label || t.kind}</td>
                  <td className="text-[12px]">
                    {t.kind === 'sftp' ? <>
                      <div>{t.host}:{t.port || 22}:{t.path || '.'}</div>
                      <div className="ui-meta"><KeyRound size={11} className="inline" /> {credName(t.credential_id)} · {t.host_key_sha256 ? 'key pinned' : 'key not pinned'}</div>
                    </> : <code>{t.path}</code>}
                  </td>
                  <td>
                    {t.last_test_at ? <>
                      <Tag tone={t.last_test_ok ? 'success' : 'danger'}>{t.last_test_ok ? 'OK' : 'Failed'}</Tag>
                      <div className="ui-meta">{ist(t.last_test_at)}</div>
                      {t.last_test_error && <div className="ui-error-text text-[11.5px]">{t.last_test_error}</div>}
                    </> : <span className="ui-meta">Never</span>}
                  </td>
                  <td>
                    {canWrite && <div className="flex gap-1 justify-end">
                      <Button size="sm" icon={Plug} loading={testing === t.id} onClick={() => test(t)}>Test</Button>
                      <ActionMenu items={[
                        { label: 'Edit', icon: Pencil, onSelect: () => setEditing(t) },
                        { label: 'Delete', icon: Trash2, danger: true, onSelect: () => setDeleting(t) },
                      ]} />
                    </div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableContainer>
      )}
      {editing && <TargetForm initial={editing.id ? editing : null} kinds={meta.kinds} roots={meta.allowed_roots || []}
        creds={creds} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); reload() }} />}
      <ConfirmDialog open={Boolean(deleting)} onClose={() => setDeleting(null)} onConfirm={remove} title="Delete target?"
        confirmLabel="Delete" message={`“${deleting?.name}” will be removed. A target still used by a schedule cannot be deleted.`} />
      <Modal open={Boolean(seenKey)} onClose={() => setSeenKey(null)} size="md" icon={KeyRound} title="Pin this host key?"
        footer={<>
          <Button variant="ghost" onClick={() => setSeenKey(null)}>Not now</Button>
          <Button variant="primary" onClick={pin}>Pin this key</Button>
        </>}>
        <p className="m-0 mb-2 text-[13px]">{seenKey?.target.host} presented this key:</p>
        <code className="block p-2 rounded text-[12px]" style={{ background: 'var(--bg-hover)', wordBreak: 'break-all' }}>{seenKey?.key}</code>
        <p className="ui-help mt-2 mb-0">Check it against the server&apos;s own fingerprint before pinning. Once pinned, uploads stop if the key ever changes.</p>
      </Modal>
    </>
  )
}

/* ── schedules ──────────────────────────────────────────────────────── */

function ScheduleForm({ initial, targets, onClose, onSaved }) {
  const toast = useToast()
  const [f, setF] = useState(() => ({ name: '', kind: 'daily_summary', fmt: 'pdf', sections: [], frequency: 'daily',
    time_of_day: '06:00', weekday: 0, day_of_month: 1, cron: '', period: 'previous_day', target_id: '',
    filename_template: '{name}-{date}.{ext}', retention_count: '', enabled: true, params: {}, ...(initial || {}) }))
  const [avail, setAvail] = useState([])
  const [preview, setPreview] = useState(null)
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setF((p) => ({ ...p, [k]: v }))

  useEffect(() => {
    let stop = false
    api.get('/audit/reports/sections', { params: { kind: f.kind } })
      .then((r) => { if (!stop) setAvail(r.data || []) }).catch(() => {})
    return () => { stop = true }
  }, [f.kind])

  const body = () => ({
    name: f.name.trim(), kind: f.kind, fmt: f.fmt, sections: f.sections.filter((s) => avail.includes(s)),
    params: f.params || {}, frequency: f.frequency, time_of_day: f.time_of_day,
    weekday: f.frequency === 'weekly' ? Number(f.weekday) : null,
    day_of_month: f.frequency === 'monthly' ? Number(f.day_of_month) : null,
    cron: f.frequency === 'cron' ? f.cron.trim() : null, period: f.period,
    target_id: f.target_id ? Number(f.target_id) : null, filename_template: f.filename_template,
    retention_count: f.retention_count === '' || f.retention_count == null ? null : Number(f.retention_count),
    enabled: f.enabled,
  })
  const doPreview = async () => {
    try {
      const r = await api.post('/report-schedules/preview', { ...body(), name: f.name.trim() || 'preview' })
      setPreview(r.data)
    } catch (e) { setPreview({ error: detail(e) }) }
  }
  const submit = async () => {
    setBusy(true)
    try {
      if (initial?.id) await api.put(`/report-schedules/${initial.id}`, body())
      else await api.post('/report-schedules', body())
      toast.success('Schedule saved')
      onSaved()
    } catch (e) { toast.error('Could not save the schedule', detail(e)) } finally { setBusy(false) }
  }
  const toggle = (s) => set('sections', f.sections.includes(s) ? f.sections.filter((x) => x !== s) : [...f.sections, s])

  return (
    <Modal open onClose={onClose} size="xl" icon={CalendarClock} title={initial?.id ? 'Edit schedule' : 'New report schedule'}
      footer={<>
        <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
        <Button onClick={doPreview}>Preview next runs</Button>
        <Button variant="primary" onClick={submit} loading={busy} disabled={!f.name.trim()}>Save</Button>
      </>}>
      <div className="flex flex-col gap-3">
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <TextField label="Name" required maxLength={120} value={f.name} onChange={(e) => set('name', e.target.value)} />
          <SelectField label="Report" value={f.kind} onChange={(e) => set('kind', e.target.value)}>
            {KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
          </SelectField>
          <SelectField label="Format" value={f.fmt} onChange={(e) => set('fmt', e.target.value)}>
            {FORMATS.map((x) => <option key={x} value={x}>{x.toUpperCase()}</option>)}
          </SelectField>
        </div>
        <div>
          <span className="ui-label">Sections</span>
          <p className="ui-help m-0">None ticked means all of them.</p>
          <div className="flex flex-wrap gap-x-4 gap-y-1 mt-1">
            {avail.map((s) => (
              <label key={s} className="flex items-center gap-1.5 text-[12.5px] cursor-pointer">
                <input type="checkbox" className="ui-check" checked={f.sections.includes(s)} onChange={() => toggle(s)} />
                {SECTION_LABEL[s] || s}
              </label>
            ))}
          </div>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <SelectField label="Frequency" value={f.frequency} onChange={(e) => set('frequency', e.target.value)}>
            <option value="daily">Daily</option><option value="weekly">Weekly</option>
            <option value="monthly">Monthly</option><option value="cron">Cron expression</option>
          </SelectField>
          {f.frequency === 'cron' ? (
            <div className="col-span-3"><TextField label="Cron (IST)" value={f.cron || ''} placeholder="30 6 * * 1-5"
              help="minute hour day-of-month month day-of-week" onChange={(e) => set('cron', e.target.value)} /></div>
          ) : <>
            {f.frequency === 'weekly' && (
              <SelectField label="Day" value={f.weekday ?? 0} onChange={(e) => set('weekday', e.target.value)}>
                {WEEKDAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
              </SelectField>
            )}
            {f.frequency === 'monthly' && (
              <TextField label="Day of month" type="number" min={1} max={28} value={f.day_of_month ?? 1}
                onChange={(e) => set('day_of_month', e.target.value)} />
            )}
            <TextField label="Time (IST)" type="time" value={f.time_of_day} onChange={(e) => set('time_of_day', e.target.value)} />
          </>}
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <SelectField label="Covers" value={f.period} onChange={(e) => set('period', e.target.value)}>
            {PERIODS.map((p) => <option key={p.value} value={p.value}>{p.label}</option>)}
          </SelectField>
          <SelectField label="Deliver to" value={f.target_id ?? ''} onChange={(e) => set('target_id', e.target.value)}>
            <option value="">Keep in Reports only</option>
            {targets.map((t) => <option key={t.id} value={t.id} disabled={!t.enabled}>{t.name}{t.enabled ? '' : ' (disabled)'}</option>)}
          </SelectField>
          <TextField label="Keep last N files" type="number" min={1} max={3650} value={f.retention_count ?? ''}
            placeholder="Keep all" help="Older delivered files are removed from the target."
            onChange={(e) => set('retention_count', e.target.value)} />
        </div>
        <TextField label="File name" maxLength={200} value={f.filename_template} onChange={(e) => set('filename_template', e.target.value)}
          help="Tokens: {name} {kind} {date} {time} {ref} {ext} — must contain {ext}. Dates and times are IST." />
        <Checkbox label="Enabled" checked={f.enabled} onChange={(e) => set('enabled', e.target.checked)} />
        {preview && (preview.error ? <Callout>{preview.error}</Callout> : (
          <div className="card-glass p-3 text-[12.5px]">
            <div className="ui-label mb-1">Next runs</div>
            <ol className="m-0 pl-5">{(preview.next_runs || []).map((t) => <li key={t}>{ist(t)}</li>)}</ol>
            {preview.period_of_first && (
              <div className="ui-meta mt-1">First run covers {ist(preview.period_of_first.start || preview.period_of_first[0])} → {ist(preview.period_of_first.end || preview.period_of_first[1])}</div>
            )}
          </div>
        ))}
      </div>
    </Modal>
  )
}

function Deliveries({ schedule, targets, onClose }) {
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    api.get(`/report-schedules/${schedule.id}/deliveries`).then((r) => setRows(r.data || [])).catch((e) => setError(detail(e)))
  }, [schedule.id])
  const tname = (id) => targets.find((t) => t.id === id)?.name || (id ? `#${id}` : '—')
  return (
    <Modal open onClose={onClose} size="xl" icon={History} title={`Deliveries — ${schedule.name}`}>
      {error ? <ErrorState description={error} /> : !rows ? <TableSkeleton rows={4} /> : rows.length === 0 ? (
        <EmptyState icon={History} title="Nothing delivered yet" />
      ) : (
        <table className="ui-table w-full text-[12.5px]">
          <thead><tr><th>When</th><th>Status</th><th>Target</th><th>File</th><th>Size</th><th>Report</th></tr></thead>
          <tbody>{rows.map((d) => (
            <tr key={d.id}>
              <td>{ist(d.delivered_at)}{d.removed_at && <div className="ui-meta">removed {ist(d.removed_at)}</div>}</td>
              <td><Tag tone={STATUS_TONE[d.status] || 'neutral'}>{d.status}</Tag>
                {d.error && <div className="ui-error-text text-[11.5px]">{d.error}</div>}</td>
              <td>{tname(d.target_id)}</td>
              <td><code style={{ wordBreak: 'break-all' }}>{d.path || '—'}</code></td>
              <td>{fmtBytes(d.bytes)}</td>
              <td>{d.report_id ? `#${d.report_id}` : '—'}</td>
            </tr>
          ))}</tbody>
        </table>
      )}
    </Modal>
  )
}

function Schedules({ canWrite, schedules, targets, reload }) {
  const toast = useToast()
  const [editing, setEditing] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const [history, setHistory] = useState(null)
  const [running, setRunning] = useState(null)
  const tname = (id) => targets.find((t) => t.id === id)?.name

  const run = async (s) => {
    setRunning(s.id)
    try {
      await api.post(`/report-schedules/${s.id}/run`)
      toast.success('Run started', 'The report is generated in the background; check its status shortly.')
      setTimeout(reload, 4000)
    } catch (e) { toast.error('Could not start the run', detail(e)) } finally { setRunning(null) }
  }
  const remove = async () => {
    try {
      await api.delete(`/report-schedules/${deleting.id}`)
      toast.success('Schedule deleted')
      setDeleting(null)
      reload()
    } catch (e) { toast.error('Could not delete', detail(e)) }
  }

  return (
    <>
      <div className="flex items-start gap-3 mb-3">
        <p className="ui-help m-0 flex-1">Schedules run in India Standard Time. Each run issues a normal, checksummed report and then copies it to the delivery target.</p>
        {canWrite && <Button variant="primary" icon={Plus} onClick={() => setEditing({})}>New schedule</Button>}
      </div>
      {schedules.length === 0 ? (
        <EmptyState icon={CalendarRange} title="No report schedules"
          description={canWrite ? 'Schedule the Daily infrastructure summary to arrive every morning.' : 'An admin can create schedules.'} />
      ) : (
        <TableContainer>
          <table className="ui-table w-full">
            <thead><tr><th>Name</th><th>Report</th><th>When</th><th>Deliver to</th><th>Next run</th><th>Last run</th><th aria-label="Actions" /></tr></thead>
            <tbody>
              {schedules.map((s) => (
                <tr key={s.id}>
                  <td className="font-medium">{s.name} {!s.enabled && <Tag>Paused</Tag>}</td>
                  <td>{KIND_LABEL[s.kind] || s.kind}<div className="ui-meta">{s.fmt.toUpperCase()} · {PERIODS.find((p) => p.value === s.period)?.label || s.period}</div></td>
                  <td>{freqText(s)}</td>
                  <td>{tname(s.target_id) || <span className="ui-meta">Reports only</span>}
                    {s.retention_count && <div className="ui-meta">keep {s.retention_count}</div>}</td>
                  <td>{s.enabled ? ist(s.next_run_at) : '—'}</td>
                  <td>
                    {s.last_run_at ? <>
                      <Tag tone={STATUS_TONE[s.last_status] || 'neutral'}>{s.last_status || 'running'}</Tag>
                      <div className="ui-meta">{ist(s.last_run_at)}</div>
                      {s.last_error && <div className="ui-error-text text-[11.5px]" style={{ maxWidth: 260 }}>{s.last_error}</div>}
                    </> : <span className="ui-meta">Never</span>}
                  </td>
                  <td>
                    <div className="flex gap-1 justify-end">
                      {canWrite && <Button size="sm" icon={Play} loading={running === s.id} onClick={() => run(s)}>Run now</Button>}
                      <ActionMenu items={[
                        { label: 'Deliveries', icon: History, onSelect: () => setHistory(s) },
                        canWrite && { label: 'Edit', icon: Pencil, onSelect: () => setEditing(s) },
                        canWrite && { label: 'Delete', icon: Trash2, danger: true, onSelect: () => setDeleting(s) },
                      ].filter(Boolean)} />
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableContainer>
      )}
      {editing && <ScheduleForm initial={editing.id ? editing : null} targets={targets}
        onClose={() => setEditing(null)} onSaved={() => { setEditing(null); reload() }} />}
      {history && <Deliveries schedule={history} targets={targets} onClose={() => setHistory(null)} />}
      <ConfirmDialog open={Boolean(deleting)} onClose={() => setDeleting(null)} onConfirm={remove} title="Delete schedule?"
        confirmLabel="Delete" message={`“${deleting?.name}” will stop running. Reports already issued are kept.`} />
    </>
  )
}

/* Scheduled reports, shown on the Reports page's Schedules tab: the
   schedules first, then the delivery targets they send to (formerly a
   separate tab). Admins edit; auditors read. */
export default function ScheduledReports() {
  const { user } = useAuth()
  const [schedules, setSchedules] = useState(null)
  const [targets, setTargets] = useState([])
  const [creds, setCreds] = useState([])
  const [error, setError] = useState(null)
  const canWrite = user?.role === 'admin'

  const load = useCallback(() => {
    Promise.all([api.get('/report-schedules'), api.get('/report-targets')])
      .then(([s, t]) => { setSchedules(s.data || []); setTargets(t.data || []); setError(null) })
      .catch((e) => setError(e?.response?.status === 403 ? 'Scheduled reports are available to admins and auditors.' : detail(e)))
  }, [])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (canWrite) api.get('/credentials').then((r) => setCreds((r.data || []).filter((c) => c.type === 'ssh'))).catch(() => {})
  }, [canWrite])
  useEffect(() => {
    // Old "Delivery targets" tab links land on the section.
    if (schedules && window.location.hash === '#targets') document.getElementById('targets')?.scrollIntoView()
  }, [schedules])

  if (error) return <ErrorState description={error} onRetry={load} />
  if (!schedules) return <TableSkeleton rows={4} />
  return (
    <>
      <h2 className="ui-section-title mb-2 inline-flex items-center gap-2" style={{ fontSize: 14 }}>
        <CalendarRange size={14} aria-hidden="true" /> Schedules <span className="ui-meta ui-num">{schedules.length}</span>
      </h2>
      <Schedules canWrite={canWrite} schedules={schedules} targets={targets} reload={load} />
      <h2 id="targets" className="ui-section-title mt-6 mb-2 inline-flex items-center gap-2" style={{ fontSize: 14 }}>
        <FolderOutput size={14} aria-hidden="true" /> Delivery targets <span className="ui-meta ui-num">{targets.length}</span>
      </h2>
      <Targets canWrite={canWrite} targets={targets} reload={load} creds={creds} />
    </>
  )
}

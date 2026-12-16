import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  FileText, Download, Plus, ShieldCheck, ShieldAlert, RefreshCw, Loader2,
} from 'lucide-react'
import api from '../../api'
import {
  Button, Card, Callout, EmptyState, ErrorState, Modal,
  SelectField, TextField, TableSkeleton, Tooltip, useToast, friendlyError,
} from '../ui'
import { fmtBytes, fmtDateTime, fmtRelative } from '../../utils/format'
import ChainStatus from './ChainStatus'

const FULL_ACCESS = ['admin', 'auditor']

const KINDS = [
  { value: 'combined', label: 'Compliance and activity' },
  { value: 'compliance', label: 'Compliance only' },
  { value: 'activity', label: 'Audit activity only' },
  { value: 'daily_summary', label: 'Daily infrastructure summary' },
]

const FORMATS = [
  { value: 'pdf', label: 'PDF — the document you hand over' },
  { value: 'xlsx', label: 'Excel — one sheet per section' },
  { value: 'xml', label: 'XML — structured, for another system' },
  { value: 'csv', label: 'CSV — a zip, one file per section' },
]

// Reports issued from the Devices tab carry their own kinds. They are not
// offered in this dialog -- an estate export needs the roster filters, and
// a device export needs a device, neither of which exists here -- but they
// are listed below like any other issued document.
const KIND_LABELS = {
  activity: 'Audit activity',
  compliance: 'Compliance',
  combined: 'Compliance and activity',
  estate: 'Device estate',
  device: 'Single device',
  daily_summary: 'Daily infrastructure summary',
}

const RANGES = [
  { value: 0, label: 'All recorded activity' },
  { value: 7, label: 'Last 7 days' },
  { value: 30, label: 'Last 30 days' },
  { value: 90, label: 'Last 90 days (one quarter)' },
  { value: 365, label: 'Last year' },
]

const SECTION_LABELS = {
  summary: 'Executive summary',
  compliance: 'Compliance posture',
  findings: 'Findings by check',
  waivers: 'Accepted risks',
  activity: 'Activity statistics',
  privileged: 'Privileged actions',
  attestation: 'Audit trail attestation',
  devices: 'Appendix: device roster',
}

const STATUS_STYLE = {
  ready: { background: 'var(--success-dim)', color: 'var(--success)' },
  pending: { background: 'var(--bg-hover)', color: 'var(--text-secondary)' },
  failed: { background: 'var(--danger-dim)', color: 'var(--danger)' },
}

function NewReportDialog({ open, onClose, sections, onCreated }) {
  const toast = useToast()
  const [kind, setKind] = useState('combined')
  const [fmt, setFmt] = useState('pdf')
  const [days, setDays] = useState(90)
  const [title, setTitle] = useState('')
  const [chosen, setChosen] = useState(() => new Set(sections))
  const [busy, setBusy] = useState(false)

  useEffect(() => { setChosen(new Set(sections)) }, [sections])

  const toggle = (s) => setChosen((prev) => {
    const next = new Set(prev)
    next.has(s) ? next.delete(s) : next.add(s)
    return next
  })

  const submit = async () => {
    setBusy(true)
    try {
      const daily = kind === 'daily_summary'
      // The daily summary has its own sections; the server uses all of
      // them, and with no period it covers the previous IST day.
      const body = daily ? { kind, fmt } : {
        kind, fmt,
        sections: sections.filter((s) => chosen.has(s)),
      }
      if (title.trim()) body.title = title.trim()
      if (days > 0) {
        body.period_start = new Date(Date.now() - days * 86400000).toISOString()
        body.period_end = new Date().toISOString()
      }
      const r = await api.post('/audit/reports', body)
      toast.success(
        `${r.data.reference} requested`,
        'Generation runs in the background; the list updates when it is ready.'
      )
      onCreated?.()
      onClose?.()
    } catch (err) {
      toast.error('Could not request the report',
        err?.response?.data?.detail || friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="md"
      icon={FileText}
      title="Issue a report"
      description="Produced once and never edited — regenerating creates a new document."
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button onClick={submit} loading={busy}
            disabled={kind !== 'daily_summary' && chosen.size === 0}>
            Generate
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <SelectField label="Scope" value={kind} onChange={(e) => setKind(e.target.value)}>
            {KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
          </SelectField>
          <SelectField label="Format" value={fmt} onChange={(e) => setFmt(e.target.value)}>
            {FORMATS.map((f) => <option key={f.value} value={f.value}>{f.label}</option>)}
          </SelectField>
          <SelectField label="Activity period" value={days}
            onChange={(e) => setDays(Number(e.target.value))}>
            {RANGES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
          </SelectField>
          <TextField label="Title (optional)" value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="e.g. Q4 ISMS evidence pack" />
        </div>

        {kind === 'daily_summary' ? (
          <p className="ui-meta m-0">
            Covers availability, the day&apos;s alarms, utilisation, changes and end-of-life
            exposure. With &ldquo;All recorded activity&rdquo; it covers the previous day (IST).
            To produce it every day, set up a schedule under Scheduled reports.
          </p>
        ) : (
        <div>
          <span className="ui-meta">Sections</span>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 mt-1.5">
            {sections.map((s) => (
              <label key={s} className="flex items-center gap-2 cursor-pointer text-[12.5px]">
                <input type="checkbox" className="ui-check" checked={chosen.has(s)}
                  onChange={() => toggle(s)} />
                <span style={{ color: 'var(--text-secondary)' }}>
                  {SECTION_LABELS[s] || s}
                </span>
              </label>
            ))}
          </div>
          <p className="ui-meta m-0 mt-2">
            The attestation section is always included in the document, whether
            or not it is ticked — a report has to state the trail state it was
            drawn against.
          </p>
        </div>
        )}
      </div>
    </Modal>
  )
}

export default function ReportsTab({ role }) {
  const toast = useToast()
  const canIssue = FULL_ACCESS.includes(role)

  const [reports, setReports] = useState([])
  const [sections, setSections] = useState([])
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const [creating, setCreating] = useState(false)
  const [verified, setVerified] = useState({})
  // Chain state lives here now that the Activity tab is gone from the UI.
  // It belongs next to the reports in any case: every report records the
  // chain head it was drawn against, and this is what says whether that
  // chain still verifies.
  const [chain, setChain] = useState(null)

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [r, s, c] = await Promise.all([
        api.get('/audit/reports'),
        api.get('/audit/reports/sections'),
        // Tolerated separately: a role that may list reports but not read
        // the chain should still get the reports rather than an error page.
        api.get('/audit/chain').catch(() => null),
      ])
      setReports(r.data)
      setSections(s.data)
      setChain(c?.data ?? null)
      setFailed(false)
    } catch (err) {
      if (err?.response?.status === 403) setFailed('forbidden')
      else setFailed(true)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  // One poll while something is generating, then stop. A permanent timer
  // would keep an idle tab talking to the server for no reason.
  const pending = useMemo(
    () => reports.some((r) => r.status === 'pending'), [reports]
  )
  useEffect(() => {
    if (!pending) return undefined
    const t = setTimeout(load, 4000)
    return () => clearTimeout(t)
  }, [pending, load])

  const download = async (report) => {
    try {
      const res = await api.get(`/audit/reports/${report.id}/download`,
        { responseType: 'blob' })
      const url = URL.createObjectURL(res.data)
      const a = document.createElement('a')
      a.href = url
      a.download = `${report.reference}.${report.fmt === 'csv' ? 'zip' : report.fmt}`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      load()
    } catch (err) {
      toast.error('Could not download the report',
        err?.response?.data?.detail || friendlyError(err))
    }
  }

  const verify = async (report) => {
    try {
      const r = await api.get(`/audit/reports/${report.id}/verify`)
      setVerified((prev) => ({ ...prev, [report.id]: r.data }))
      if (r.data.ok) {
        toast.success('File intact',
          'Byte-for-byte the document that was issued.')
      } else {
        toast.error('Integrity check failed', r.data.reason)
      }
    } catch (err) {
      toast.error('Could not verify the report', friendlyError(err))
    }
  }

  if (loading) return <TableSkeleton rows={5} columns={5} dense />

  if (failed === 'forbidden') {
    return (
      <Callout tone="info" icon={ShieldAlert}>
        Reports require the admin or auditor role. They concentrate credential
        weaknesses, account names and the full device roster into one portable
        file, so they are held to a higher bar than the pages they summarise.
      </Callout>
    )
  }
  if (failed) {
    return <ErrorState title="Unable to load reports"
      description="The request could not be completed." onRetry={load} />
  }

  return (
    <div className="flex flex-col flex-1 min-h-0">
      <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
        <ChainStatus chain={chain} canVerify={canIssue} onRefresh={load} />
        <div className="flex items-center gap-2">
          <Button size="sm" icon={RefreshCw} onClick={load}>Refresh</Button>
          {canIssue && (
            <Button icon={Plus} onClick={() => setCreating(true)}>Issue a report</Button>
          )}
        </div>
      </div>

      <p className="ui-meta mt-0 mb-3">
        Issued documents. Each carries the checksum of the file and the audit
        chain head it was drawn against, so it can be shown later to be the
        one that was issued.
      </p>

      {reports.length === 0 ? (
        <EmptyState
          icon={FileText}
          title="No reports issued"
          description="A report reads from a stored compliance run rather than recomputing, so it keeps saying what it said on the day it was issued."
          action={canIssue
            ? <Button icon={Plus} onClick={() => setCreating(true)}>Issue a report</Button>
            : null}
        />
      ) : (
        <Card className="overflow-y-auto flex-1 min-h-0 p-0">
          <table className="ui-table ui-table-dense">
            <thead>
              <tr>
                <th scope="col" style={{ width: 84 }}>Ref</th>
                <th scope="col">Title</th>
                <th scope="col" style={{ width: 70 }}>Format</th>
                <th scope="col" style={{ width: 130 }}>Issued</th>
                <th scope="col" style={{ width: 110 }}>Chain</th>
                <th scope="col" style={{ width: 90 }}>Status</th>
                <th scope="col" style={{ width: 170 }} />
              </tr>
            </thead>
            <tbody>
              {reports.map((r) => {
                const v = verified[r.id]
                return (
                  <tr key={r.id}>
                    <td className="ui-cell-mono">{r.reference}</td>
                    <td>
                      <span className="ui-cell-primary block truncate">{r.title}</span>
                      <span className="ui-meta">
                        {KIND_LABELS[r.kind] || r.kind} · {r.sections.length} sections
                        {r.compliance_run_id && ` · run ${r.compliance_run_id}`}
                        {r.file_bytes ? ` · ${fmtBytes(r.file_bytes)}` : ''}
                      </span>
                      {r.error && (
                        <span className="ui-meta block" style={{ color: 'var(--danger)' }}>
                          {r.error}
                        </span>
                      )}
                    </td>
                    <td className="uppercase ui-meta">{r.fmt}</td>
                    <td className="ui-meta">
                      <span title={fmtDateTime(r.created_at)}>
                        {fmtRelative(r.created_at)}
                      </span>
                      <span className="block">{r.requested_by}</span>
                    </td>
                    <td>
                      {r.chain_head_seq ? (
                        <Tooltip content={`Head ${r.chain_head_seq} · ${r.chain_head_hash}`}>
                          <span className="ui-meta flex items-center gap-1">
                            {r.chain_verified
                              ? <ShieldCheck size={11} style={{ color: 'var(--success)' }} />
                              : <ShieldAlert size={11} style={{ color: 'var(--danger)' }} />}
                            seq {r.chain_head_seq}
                          </span>
                        </Tooltip>
                      ) : <span className="ui-meta">—</span>}
                    </td>
                    <td>
                      <span className="ui-badge flex items-center gap-1"
                        style={STATUS_STYLE[r.status]}>
                        {r.status === 'pending' && (
                          <Loader2 size={10} className="animate-spin" aria-hidden="true" />
                        )}
                        {r.status}
                      </span>
                    </td>
                    <td className="ui-cell-actions">
                      {r.status === 'ready' && (
                        <span className="flex items-center gap-1 justify-end">
                          <Button size="sm" variant="ghost" onClick={() => verify(r)}
                            title={v ? (v.ok ? 'Verified intact' : v.reason) : 'Re-hash the stored file'}>
                            {v
                              ? (v.ok ? 'Intact' : 'Altered')
                              : 'Verify'}
                          </Button>
                          <Button size="sm" icon={Download} onClick={() => download(r)}>
                            Download
                          </Button>
                        </span>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </Card>
      )}

      <NewReportDialog
        open={creating}
        onClose={() => setCreating(false)}
        sections={sections}
        onCreated={load}
      />
    </div>
  )
}

import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Play, RefreshCw, ChevronDown, ChevronRight, FileCheck2, ExternalLink,
  ClipboardCheck, Info, ShieldCheck,
} from 'lucide-react'
import api from '../../api'
import {
  Button, Card, Callout, EmptyState, ErrorState, SelectField,
  SegmentedControl, TableSkeleton, Tooltip, useToast, friendlyError,
} from '../ui'
import { fmtDateTime, fmtRelative } from '../../utils/format'
import WaiverDialog from './WaiverDialog'
import WaiversPanel from './WaiversPanel'
import {
  SEVERITIES, SEVERITY_STYLE, STATUS_STYLE, groupByCheck, isOpen,
  severityRank, tagsFrom,
} from './complianceMeta'

const FULL_ACCESS = ['admin', 'auditor']

/** A run's outcome, as checks rather than findings. */
function ScoreHeader({ run, previous, onRun, running, canRun }) {
  if (!run) return null
  const total = run.checks_evaluated || 1
  const clean = run.checks_passing
  const rate = Math.round((clean / total) * 100)
  const delta = previous ? run.checks_failing - previous.checks_failing : null

  const cells = [
    { label: 'Failing', value: run.checks_failing, tone: 'var(--danger)' },
    { label: 'Warning', value: run.checks_warning, tone: 'var(--warning)' },
    { label: 'Accepted', value: run.checks_waived, tone: 'var(--accent-text)' },
    { label: 'Passing', value: run.checks_passing, tone: 'var(--success)' },
  ]

  return (
    <Card className="p-4 mb-4">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-5">
          <div>
            {/* Checks, not findings. "Seven checks failing" is actionable;
                a finding count rises with the size of the estate. */}
            <div className="flex items-baseline gap-2">
              <span className="ui-num" style={{ fontSize: 30, fontWeight: 600,
                color: run.checks_failing ? 'var(--danger)' : 'var(--success)' }}>
                {rate}%
              </span>
              <span className="ui-meta">of {total} checks clean</span>
            </div>
            <p className="ui-meta m-0">
              Run {run.id} · {fmtRelative(run.started_at)} · {run.devices_evaluated} devices
              {delta !== null && delta !== 0 && (
                <span style={{ color: delta > 0 ? 'var(--danger)' : 'var(--success)' }}>
                  {' '}· {delta > 0 ? '+' : ''}{delta} vs previous
                </span>
              )}
            </p>
          </div>

          <div className="flex items-center gap-3">
            {cells.map((c) => (
              <div key={c.label} className="text-center">
                <div className="ui-num" style={{ fontSize: 18, color: c.tone }}>
                  {c.value}
                </div>
                <div className="ui-meta">{c.label}</div>
              </div>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-2">
          {run.count_error > 0 && (
            <Tooltip content="A check raised an error — its result is unknown, not clean.">
              <span className="ui-badge" style={STATUS_STYLE.error}>
                {run.count_error} not evaluated
              </span>
            </Tooltip>
          )}
          {canRun && (
            <Button icon={Play} onClick={onRun} loading={running}>Run now</Button>
          )}
        </div>
      </div>
    </Card>
  )
}

/**
 * Pass/fail across recent runs.
 *
 * Inline SVG rather than a chart library: this is one series of a dozen
 * points and the page already lazy-loads enough. Runs made under a
 * different `checks_version` measured different rules, so the line breaks
 * at those points instead of implying a like-for-like move.
 */
function Trend({ points }) {
  if (!points || points.length < 2) return null
  const w = 220
  const h = 34
  const max = Math.max(1, ...points.map((p) => p.checks_failing))
  const step = w / (points.length - 1)
  const y = (v) => h - 2 - (v / max) * (h - 6)

  const segments = []
  let current = []
  points.forEach((p, i) => {
    const point = [i * step, y(p.checks_failing)]
    if (i > 0 && !p.comparable) {
      if (current.length) segments.push(current)
      current = [point]
    } else {
      current.push(point)
    }
  })
  if (current.length) segments.push(current)

  const incomparable = points.some((p) => !p.comparable)

  return (
    <div className="flex items-center gap-2">
      <svg width={w} height={h} role="img"
        aria-label={`Checks failing across the last ${points.length} runs`}>
        {segments.map((seg, i) => (
          <polyline
            key={i}
            fill="none"
            stroke="var(--danger)"
            strokeWidth="1.6"
            points={seg.map(([x, yy]) => `${x},${yy}`).join(' ')}
          />
        ))}
        {points.map((p, i) => (
          <circle key={p.run_id} cx={i * step} cy={y(p.checks_failing)} r="1.8"
            fill={p.comparable ? 'var(--danger)' : 'var(--text-muted)'} />
        ))}
      </svg>
      <span className="ui-meta">
        checks failing, last {points.length} runs
        {incomparable && (
          <Tooltip content="The line breaks where the rule set changed. Runs made under a different policy are not comparable.">
            <span style={{ color: 'var(--warning)' }}> · rules changed</span>
          </Tooltip>
        )}
      </span>
    </div>
  )
}

function CheckGroup({ group, canApprove, onWaive }) {
  const [open, setOpen] = useState(false)
  const style = STATUS_STYLE[group.status] || STATUS_STYLE.pass
  const Icon = style.icon
  const objects = group.findings.filter((f) => f.object_id || f.object_label)
  const summary = group.findings.find(
    (f) => f.object_type === 'estate' && f.observed?.affected
  )

  return (
    <div style={{ borderBottom: '1px solid var(--border)' }}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="w-full flex items-center gap-3 px-3 py-2.5 text-left row-hover"
        style={{ background: 'transparent', border: 0, cursor: 'pointer' }}
      >
        {open ? <ChevronDown size={14} className="shrink-0" />
              : <ChevronRight size={14} className="shrink-0" />}
        <span className="ui-badge shrink-0" style={SEVERITY_STYLE[group.severity]}>
          {group.severity}
        </span>
        <span className="ui-cell-mono shrink-0" style={{ width: 80 }}>
          {group.checkId}
        </span>
        <span className="flex-1 min-w-0 truncate ui-cell-primary">{group.title}</span>
        {group.tags.map((t) => (
          <span key={t} className="ui-badge shrink-0"
            style={{ background: 'var(--bg-hover)', color: 'var(--text-muted)' }}>
            {t}
          </span>
        ))}
        <span className="ui-badge shrink-0 flex items-center gap-1" style={style}>
          <Icon size={11} aria-hidden="true" />
          {style.label}
          {objects.length > 0 && <span className="ui-num">{objects.length}</span>}
        </span>
      </button>

      {open && (
        <div className="px-3 pb-3 pl-10 flex flex-col gap-2.5">
          <p className="ui-meta m-0">
            <strong style={{ color: 'var(--text-secondary)' }}>Policy:</strong>{' '}
            {group.expected}
          </p>

          {summary && (
            <Callout tone="warning" icon={Info}>
              {summary.message}
            </Callout>
          )}

          {objects.length === 0 && !summary && (
            <p className="ui-meta m-0">
              {group.findings[0]?.message || 'Nothing to report for this check.'}
            </p>
          )}

          {objects.map((f) => (
            <div key={f.id} className="flex items-start gap-2.5 text-[12.5px]"
              style={{
                padding: '8px 10px',
                background: 'var(--bg-elevated)',
                border: '1px solid var(--border)',
                borderRadius: 'var(--r-md)',
              }}>
              <span className="ui-badge shrink-0" style={STATUS_STYLE[f.status]}>
                {STATUS_STYLE[f.status]?.label || f.status}
              </span>
              <span className="flex-1 min-w-0">
                <span className="block" style={{ color: 'var(--text-primary)' }}>
                  {f.message || f.object_label}
                </span>
                {f.waiver && (
                  <span className="ui-meta block" style={{ color: 'var(--accent-text)' }}>
                    Accepted by {f.waiver.approved_by}
                    {f.waiver.expires_at
                      ? ` until ${fmtDateTime(f.waiver.expires_at).split(',')[0]}`
                      : ' with no end date'}
                    {' — '}{f.waiver.reason}
                  </span>
                )}
                {f.first_seen_run_id && f.first_seen_run_id !== f.run_id && (
                  <span className="ui-meta block">
                    Open since run {f.first_seen_run_id}
                  </span>
                )}
              </span>
              {f.object_type === 'device' && f.object_id && (
                <Link to={`/inventory/${f.object_id}`} className="shrink-0"
                  style={{ color: 'var(--accent-text)' }} aria-label="Open device">
                  <ExternalLink size={12} />
                </Link>
              )}
              {canApprove && isOpen(f.status) && (
                <Button size="sm" variant="ghost" icon={FileCheck2}
                  onClick={() => onWaive(f)}>
                  Accept
                </Button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export default function ComplianceTab({ role }) {
  const toast = useToast()
  const canRun = FULL_ACCESS.includes(role)

  const [run, setRun] = useState(null)
  const [previous, setPrevious] = useState(null)
  const [findings, setFindings] = useState([])
  const [trend, setTrend] = useState([])
  const [loading, setLoading] = useState(true)
  const [failed, setFailed] = useState(false)
  const [running, setRunning] = useState(false)
  const [view, setView] = useState('open')
  const [severity, setSeverity] = useState('')
  const [tag, setTag] = useState('')
  const [waiving, setWaiving] = useState(null)
  const [section, setSection] = useState('findings')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const latest = await api.get('/audit/compliance/runs/latest')
      const [f, t, runs] = await Promise.all([
        api.get(`/audit/compliance/runs/${latest.data.id}/findings`, {
          params: { limit: 2000 },
        }),
        api.get('/audit/compliance/trend', { params: { limit: 20 } }),
        api.get('/audit/compliance/runs', { params: { limit: 2 } }),
      ])
      setRun(latest.data)
      setFindings(f.data)
      setTrend(t.data)
      setPrevious(runs.data[1] || null)
      setFailed(false)
    } catch (err) {
      if (err?.response?.status === 404) {
        setRun(null)
        setFindings([])
        setFailed(false)
      } else {
        setFailed(true)
      }
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])

  const evaluate = async () => {
    setRunning(true)
    try {
      const r = await api.post('/audit/compliance/runs')
      toast.success(
        `Run ${r.data.id} complete`,
        `${r.data.checks_failing} failing, ${r.data.checks_warning} warning, ${r.data.checks_passing} passing.`
      )
      load()
    } catch (err) {
      toast.error('The compliance run failed',
        err?.response?.data?.detail || friendlyError(err))
    } finally {
      setRunning(false)
    }
  }

  const visible = useMemo(() => {
    let rows = findings
    if (view === 'open') rows = rows.filter((f) => isOpen(f.status))
    else if (view === 'waived') rows = rows.filter((f) => f.status === 'waived')
    else if (view === 'clean') {
      rows = rows.filter((f) => f.status === 'pass' || f.status === 'skip')
    }
    if (severity) rows = rows.filter((f) => f.severity === severity)
    if (tag) rows = rows.filter((f) => (f.tags || []).includes(tag))
    return rows
  }, [findings, view, severity, tag])

  const groups = useMemo(() => groupByCheck(visible), [visible])
  const tags = useMemo(() => tagsFrom(findings), [findings])

  const counts = useMemo(() => ({
    open: findings.filter((f) => isOpen(f.status)).length,
    waived: findings.filter((f) => f.status === 'waived').length,
    clean: findings.filter((f) => f.status === 'pass' || f.status === 'skip').length,
  }), [findings])

  if (loading) return <TableSkeleton rows={10} columns={4} dense />
  if (failed) {
    return (
      <ErrorState
        title="Unable to load compliance results"
        description="The query could not be completed."
        onRetry={load}
      />
    )
  }

  if (!run) {
    return (
      <div className="flex flex-col gap-3">
        <Callout tone="info" icon={ShieldCheck}>
          The checks have never been run here. An empty findings list would read
          as “nothing is wrong”, which is not the same as “nothing has been
          checked”.
        </Callout>
        <EmptyState
          icon={ClipboardCheck}
          title="No compliance run yet"
          description="Evaluate devices, credentials, configuration backups, monitoring coverage, alerts and inventory against the rule set in compliance_policy.yml."
          action={canRun
            ? <Button icon={Play} onClick={evaluate} loading={running}>Run the checks</Button>
            : null}
        />
      </div>
    )
  }

  return (
    <div className="flex flex-col flex-1 min-h-0">
      <ScoreHeader run={run} previous={previous} onRun={evaluate}
        running={running} canRun={canRun} />

      <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
        <SegmentedControl
          ariaLabel="Finding view"
          value={section}
          onChange={setSection}
          items={[
            { key: 'findings', label: 'Findings' },
            { key: 'waivers', label: 'Waivers' },
          ]}
        />
        <div className="flex items-center gap-3">
          <Trend points={trend} />
          <Button size="sm" icon={RefreshCw} onClick={load}>Refresh</Button>
        </div>
      </div>

      {section === 'waivers' ? (
        <WaiversPanel canApprove={canRun} onChanged={load} />
      ) : (
        <>
          <div className="flex flex-wrap items-end gap-3 mb-3">
            <SegmentedControl
              ariaLabel="Status filter"
              value={view}
              onChange={setView}
              items={[
                { key: 'open', label: 'Needs attention', count: counts.open },
                { key: 'waived', label: 'Accepted', count: counts.waived },
                { key: 'clean', label: 'Clean', count: counts.clean },
                { key: 'all', label: 'All', count: findings.length },
              ]}
            />
            <SelectField label="Severity" value={severity}
              onChange={(e) => setSeverity(e.target.value)} className="min-w-[130px]">
              <option value="">Any severity</option>
              {SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
            </SelectField>
            {tags.length > 0 && (
              <SelectField label="Control" value={tag}
                onChange={(e) => setTag(e.target.value)} className="min-w-[150px]">
                <option value="">Any control</option>
                {tags.map((t) => <option key={t} value={t}>{t}</option>)}
              </SelectField>
            )}
          </div>

          <Card className="overflow-y-auto flex-1 min-h-0 p-0">
            {groups.length === 0 ? (
              <EmptyState
                icon={ClipboardCheck}
                title="Nothing matches"
                description="No findings match the selected view and filters."
              />
            ) : (
              groups
                .slice()
                .sort((a, b) => severityRank(a.severity) - severityRank(b.severity))
                .map((g) => (
                  <CheckGroup key={g.checkId} group={g} canApprove={canRun}
                    onWaive={setWaiving} />
                ))
            )}
          </Card>

          <p className="ui-meta mt-2 mb-0">
            Run {run.id} · rule set <code>{run.checks_version}</code> ·
            {' '}audit chain head {run.chain_head_seq ?? '—'} ·
            {' '}{fmtDateTime(run.started_at)}
          </p>
        </>
      )}

      <WaiverDialog
        open={Boolean(waiving)}
        onClose={() => setWaiving(null)}
        finding={waiving}
        onCreated={load}
      />
    </div>
  )
}

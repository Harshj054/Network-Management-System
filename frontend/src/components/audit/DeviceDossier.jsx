import { deviceName } from '../../utils/device'
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Server, Activity, Package, Network, History, ExternalLink, Clock, FileDown,
} from 'lucide-react'
import api from '../../api'
import {
  Modal, Button, Card, Callout, EmptyState, ErrorState, PanelSkeleton,
} from '../ui'
import { fmtDateTime, fmtRelative } from '../../utils/format'
import ObjectHistory from './ObjectHistory'
import ExportDialog from './ExportDialog'
import {
  BLANK, IDENTITY_FIELDS, SEVERITY_STYLE, SNMP_STYLE, STATUS_STYLE,
  deviceTypeLabel, fmtHours, fmtMetric, metricLabel,
} from './deviceMeta'

/**
 * Everything on file for one device.
 *
 * Four sections in a fixed order, and all four are rendered even when they
 * are empty. A section that disappears when it has nothing in it leaves the
 * reader unable to tell "nothing is installed" from "we never looked", and
 * that distinction is most of what this panel is for: on this estate the
 * software inventory covers eight devices out of a thousand, so an absent
 * Software section would be the normal case and would say nothing.
 *
 * No verdicts here. Values that are not recorded render as an em-dash. The
 * only judgement displayed is one the compliance engine made against a
 * stored policy version, and that lives in its own tab.
 */

function Row({ label, children, mono = false }) {
  const empty = children === null || children === undefined || children === ''
  return (
    <div className="flex items-baseline gap-3 py-1.5"
      style={{ borderBottom: '1px solid var(--border-subtle)' }}>
      <dt className="shrink-0" style={{ width: 150, color: 'var(--text-muted)', fontSize: 13 }}>
        {label}
      </dt>
      <dd className={`m-0 flex-1 min-w-0 ${mono ? 'ui-num' : ''}`}
        style={{ color: empty ? 'var(--text-muted)' : 'var(--text-primary)' }}
        /* The em-dash is the recorded state: nothing is on file. Spelled out
           for a screen reader, which would otherwise announce punctuation. */
        title={empty ? 'Not recorded' : undefined}
      >
        {empty
          ? <span aria-label="Not recorded">{BLANK}</span>
          : children}
      </dd>
    </div>
  )
}

function Section({ icon: Icon, title, subtitle, right, children }) {
  return (
    <Card className="p-4">
      <div className="flex items-start justify-between gap-3 mb-2">
        <div className="flex items-center gap-2 min-w-0">
          <Icon size={15} style={{ color: 'var(--text-muted)' }} aria-hidden="true" />
          <h3 className="m-0 truncate" style={{ fontSize: 14, fontWeight: 600 }}>{title}</h3>
        </div>
        {right}
      </div>
      {subtitle && <p className="ui-meta mt-0 mb-3">{subtitle}</p>}
      {children}
    </Card>
  )
}

function Badge({ styleMap, value }) {
  if (!value) return null
  return (
    <span className="ui-badge" style={styleMap[value] || styleMap.unknown}>
      {value}
    </span>
  )
}

// `role` gates the export button only. Everything displayed here is
// already filtered by the API to what the caller may see -- the history
// count included -- so a second check over the content could only disagree
// with the first.
const EXPORT_ROLES = ['admin', 'auditor']

export default function DeviceDossier({ open, onClose, deviceId, role }) {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [exporting, setExporting] = useState(false)

  const load = useCallback(async () => {
    if (!open || !deviceId) return
    setLoading(true)
    try {
      const r = await api.get(`/audit/devices/${deviceId}`)
      setData(r.data)
      setError(null)
    } catch (err) {
      setData(null)
      setError(err)
    } finally {
      setLoading(false)
    }
  }, [open, deviceId])

  useEffect(() => { load() }, [load])

  const id = data?.identity
  const label = id ? (deviceName(id)) : ''

  return (
    <>
      <Modal
        open={open}
        onClose={onClose}
        size="xl"
        icon={Server}
        title={loading ? 'Device record' : label}
        /* The IP is only repeated when it is not already the title. With no
           hostname on file the title *is* the IP, and the header read
           "10.200.10.1 / 10.200.10.1 - 3 of 8 ...". That is the common case
           here: 945 of 1017 devices have no hostname. */
        description={id
          ? [(id.display_name || id.hostname) ? id.ip_address : null,
             `${id.fields_recorded} of ${id.fields_tracked} identity fields recorded`]
            .filter(Boolean).join(' · ')
          : undefined}
        footer={
          <div className="flex items-center justify-between w-full gap-2">
            <Link to={`/devices/${deviceId}`} style={{ color: 'var(--accent-text)', fontSize: 13 }}>
              <span className="flex items-center gap-1.5">
                <ExternalLink size={13} aria-hidden="true" />
                Open in Inventory
              </span>
            </Link>
            <span className="flex items-center gap-2">
              {EXPORT_ROLES.includes(role) && (
                <Button size="sm" icon={FileDown} onClick={() => setExporting(true)}
                  disabled={loading || !data}>
                  Export
                </Button>
              )}
              <Button variant="ghost" onClick={onClose}>Close</Button>
            </span>
          </div>
        }
      >
        {loading ? (
          <PanelSkeleton />
        ) : error ? (
          <ErrorState
            title="Unable to load the device record"
            description="The dossier query could not be completed."
            onRetry={load}
          />
        ) : !data ? null : (
          <div className="flex flex-col gap-3">

            {/* ── identity ───────────────────────────────────────────── */}
            <Section
              icon={Server}
              title="Identity and reachability"
              subtitle="As recorded in the inventory. Blank means no value has ever been recorded for that field."
              right={
                <div className="flex items-center gap-1.5 shrink-0">
                  <Badge styleMap={STATUS_STYLE} value={id.status} />
                  <span className="ui-badge" style={SNMP_STYLE[id.snmp_status] || SNMP_STYLE.unknown}>
                    SNMP {id.snmp_status}
                  </span>
                </div>
              }
            >
              <dl className="m-0">
                <Row label="IP address" mono>{id.ip_address}</Row>
                {IDENTITY_FIELDS.filter((f) => !['status', 'snmp_status'].includes(f.key)).map((f) => (
                  <Row key={f.key} label={f.label}>
                    {f.key === 'device_type' ? deviceTypeLabel(id.device_type) : id[f.key]}
                  </Row>
                ))}
                <Row label="First recorded">
                  {id.first_seen && (
                    <span title={fmtDateTime(id.first_seen)}>{fmtRelative(id.first_seen)}</span>
                  )}
                </Row>
                <Row label="Record last changed">
                  {id.last_changed && (
                    <span title={fmtDateTime(id.last_changed)}>{fmtRelative(id.last_changed)}</span>
                  )}
                </Row>
              </dl>
            </Section>

            {/* ── monitoring ─────────────────────────────────────────── */}
            <Section
              icon={Activity}
              title="Monitoring and alerts"
              subtitle={`Metrics collected in the last ${data.monitoring.window_hours} hours. An older datapoint means the device was polled once but is not being polled now.`}
            >
              <dl className="m-0 mb-3">
                <Row label="Currently polled">
                  {data.monitoring.polled
                    ? `Yes — ${data.monitoring.metrics.length} metric${data.monitoring.metrics.length !== 1 ? 's' : ''}, ${data.monitoring.series_total} series`
                    : 'No'}
                </Row>
                <Row label="Last datapoint">
                  {data.monitoring.last_metric_at
                    ? (
                      <span title={fmtDateTime(data.monitoring.last_metric_at)}>
                        {fmtRelative(data.monitoring.last_metric_at)}
                      </span>
                    )
                    /* Never, rather than blank: this is a measured absence,
                       not a field nobody filled in. */
                    : <span style={{ color: 'var(--text-secondary)' }}>Never polled</span>}
                </Row>
                <Row label="Open alerts">
                  {data.monitoring.open_alerts > 0
                    ? (
                      <span className="flex items-center gap-2">
                        <Badge styleMap={SEVERITY_STYLE} value={data.monitoring.worst_open_severity} />
                        {data.monitoring.open_critical > 0 && `${data.monitoring.open_critical} critical`}
                        {data.monitoring.open_critical > 0 && data.monitoring.open_warning > 0 && ', '}
                        {data.monitoring.open_warning > 0 && `${data.monitoring.open_warning} warning`}
                      </span>
                    )
                    : <span style={{ color: 'var(--text-secondary)' }}>None open</span>}
                </Row>
                <Row label="Oldest open alert">
                  {fmtHours(data.monitoring.oldest_open_hours)}
                </Row>
                <Row label="Resolved alerts">
                  {data.monitoring.resolved_alerts > 0
                    ? data.monitoring.resolved_alerts
                    : <span style={{ color: 'var(--text-secondary)' }}>None</span>}
                </Row>
              </dl>

              {data.monitoring.metrics.length > 0 && (
                <table className="ui-table ui-table-dense">
                  <thead>
                    <tr>
                      <th scope="col">Metric</th>
                      <th scope="col" style={{ width: 80, textAlign: 'right' }}>Series</th>
                      <th scope="col" style={{ width: 120, textAlign: 'right' }}>Latest</th>
                      <th scope="col" style={{ width: 130 }}>Collected</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.monitoring.metrics.map((m) => (
                      <tr key={m.metric_name}>
                        <td className="ui-cell-primary">{metricLabel(m.metric_name)}</td>
                        <td className="ui-num" style={{ textAlign: 'right' }}>{m.series}</td>
                        <td className="ui-num" style={{ textAlign: 'right' }}>
                          {/* Withheld on purpose when the metric carries more
                              than one series: one interface's counter is not
                              the device's value. */}
                          {m.last_value !== null && m.last_value !== undefined
                            ? fmtMetric(m.last_value)
                            : (
                              <span style={{ color: 'var(--text-muted)' }}
                                title={m.series > 1
                                  ? `${m.series} series under this name — no single value to report`
                                  : 'Not recorded'}>
                                {BLANK}
                              </span>
                            )}
                        </td>
                        <td style={{ color: 'var(--text-muted)' }}>
                          {m.last_at && (
                            <span title={fmtDateTime(m.last_at)}>{fmtRelative(m.last_at)}</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}

              {data.monitoring.alerts.length > 0 && (
                <div className="mt-3">
                  <p className="ui-meta mt-0 mb-1.5">
                    Alerts, unresolved first
                    {data.monitoring.alerts_truncated && ' — showing the most recent 100'}
                  </p>
                  <table className="ui-table ui-table-dense">
                    <thead>
                      <tr>
                        <th scope="col" style={{ width: 86 }}>Severity</th>
                        <th scope="col">Message</th>
                        <th scope="col" style={{ width: 110 }}>Triggered</th>
                        <th scope="col" style={{ width: 110 }}>Open for</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.monitoring.alerts.map((a) => (
                        <tr key={a.id}>
                          <td><Badge styleMap={SEVERITY_STYLE} value={a.severity} /></td>
                          <td className="ui-cell-primary">{a.message}</td>
                          <td style={{ color: 'var(--text-muted)' }}>
                            {a.triggered_at && (
                              <span title={fmtDateTime(a.triggered_at)}>
                                {fmtRelative(a.triggered_at)}
                              </span>
                            )}
                          </td>
                          <td style={{ color: 'var(--text-muted)' }}>
                            {a.resolved_at
                              ? `${fmtHours(a.age_hours) || BLANK} (resolved)`
                              : fmtHours(a.age_hours)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {!data.monitoring.polled && data.monitoring.open_alerts === 0
                && data.monitoring.alerts.length === 0 && (
                <EmptyState
                  icon={Activity}
                  title="Nothing is being collected for this device"
                  description={data.monitoring.last_metric_at
                    ? 'It has been polled before, but not within the window above.'
                    : 'No metric has ever been recorded against it.'}
                />
              )}
            </Section>

            {/* ── software ───────────────────────────────────────────── */}
            <Section
              icon={Package}
              title="Installed software"
              subtitle="Collected by the agent script. Absent here means nothing has been collected, not that nothing is installed."
              right={data.software.count > 0 && (
                <span className="ui-meta shrink-0">
                  {data.software.count.toLocaleString()} recorded
                  {data.software.last_discovered_at
                    && ` · ${fmtRelative(data.software.last_discovered_at)}`}
                </span>
              )}
            >
              {data.software.count === 0 ? (
                <EmptyState
                  icon={Package}
                  title="No software inventory"
                  description="No package list has been collected from this device."
                />
              ) : (
                <>
                  {data.software.truncated && (
                    <Callout tone="info" className="mb-2">
                      Showing {data.software.entries.length.toLocaleString()} of{' '}
                      {data.software.count.toLocaleString()} packages. The full list
                      is in a generated report.
                    </Callout>
                  )}
                  <div style={{ maxHeight: 260, overflowY: 'auto' }}>
                    <table className="ui-table ui-table-dense">
                      <thead>
                        <tr>
                          <th scope="col">Package</th>
                          <th scope="col" style={{ width: 130 }}>Discovered</th>
                        </tr>
                      </thead>
                      <tbody>
                        {data.software.entries.map((s, i) => (
                          <tr key={`${s.software_name}-${i}`}>
                            <td className="ui-cell-primary">{s.software_name}</td>
                            <td style={{ color: 'var(--text-muted)' }}>
                              {s.discovered_at && (
                                <span title={fmtDateTime(s.discovered_at)}>
                                  {fmtRelative(s.discovered_at)}
                                </span>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </Section>

            {/* ── topology ───────────────────────────────────────────── */}
            <Section
              icon={Network}
              title="Topology"
              subtitle="Links recorded against this device. Direction is which end of the stored link this device sits on."
              right={data.topology.link_count > 0 && (
                <span className="ui-meta shrink-0">
                  {data.topology.link_count} link{data.topology.link_count !== 1 ? 's' : ''}
                </span>
              )}
            >
              {data.topology.neighbours.length === 0 ? (
                <EmptyState
                  icon={Network}
                  title="No links recorded"
                  description="Neither discovery nor a manual link has attached this device to another."
                />
              ) : (
                <div style={{ maxHeight: 260, overflowY: 'auto' }}>
                  <table className="ui-table ui-table-dense">
                    <thead>
                      <tr>
                        <th scope="col">Neighbour</th>
                        <th scope="col" style={{ width: 120 }}>This end</th>
                        <th scope="col" style={{ width: 120 }}>Far end</th>
                        <th scope="col" style={{ width: 90 }}>Source</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.topology.neighbours.map((n, i) => (
                        <tr key={`${n.device_id}-${n.direction}-${i}`}>
                          <td className="ui-cell-primary">
                            <span className="flex items-center gap-1.5">
                              {deviceName(n)}
                              {(n.display_name || n.hostname) && (
                                <span className="ui-num" style={{ color: 'var(--text-muted)' }}>
                                  {n.ip_address}
                                </span>
                              )}
                            </span>
                          </td>
                          <td style={{ color: n.local_interface ? undefined : 'var(--text-muted)' }}>
                            {n.local_interface || BLANK}
                          </td>
                          <td style={{ color: n.remote_interface ? undefined : 'var(--text-muted)' }}>
                            {n.remote_interface || BLANK}
                          </td>
                          <td style={{ color: 'var(--text-muted)' }}>{n.link_type}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Section>

            {/* ── change history ─────────────────────────────────────── */}
            <Section
              icon={History}
              title="Change history"
              subtitle="Changes to this device's record, from the tamper-evident activity trail."
              right={
                <Button size="sm" variant="ghost" icon={History}
                  onClick={() => setHistoryOpen(true)}
                  disabled={data.history_count === 0}>
                  {data.history_count === 0
                    ? 'Nothing recorded'
                    : `View ${data.history_count} change${data.history_count !== 1 ? 's' : ''}`}
                </Button>
              }
            >
              {data.history_predates_trail && (
                /* Stated, not implied. "1 change" on a device that predates
                   the trail would read as the complete history of the device. */
                <Callout tone="info" icon={Clock}>
                  This device was recorded before the audit trail was switched
                  on, so its history here starts from that point and cannot be
                  complete.
                </Callout>
              )}
              {data.history_count === 0 && !data.history_predates_trail && (
                <p className="ui-meta m-0">
                  No change has been recorded against this device since the
                  trail started.
                </p>
              )}
            </Section>
          </div>
        )}
      </Modal>

      <ObjectHistory
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        objectType="device"
        objectId={deviceId}
        label={label}
      />

      <ExportDialog
        open={exporting}
        onClose={() => setExporting(false)}
        scope="device"
        deviceId={deviceId}
        deviceLabel={label}
      />
    </>
  )
}

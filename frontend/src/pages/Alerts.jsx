import { deviceName } from '../utils/device'
import GroupSelect from '../components/subnets/GroupSelect'
import useGroupScope from '../components/subnets/useGroupScope'
import { useState, useEffect, useMemo, useCallback } from 'react'
import { useNavigate } from 'react-router-dom'
import api from '../api'
import { useRealtime } from '../context/RealtimeContext'
import {
  CheckCircle2, Trash2, Plus, ShieldAlert, SlidersHorizontal, Bell,
} from 'lucide-react'
import {
  PageHeader, Button, SearchInput, Tabs, StatusBadge, Value,
  TableContainer, TableToolbar, TableFooter, EmptyState, ErrorState, Callout,
  TableSkeleton, Modal, ConfirmDialog, ActionMenu, SelectField, TextField,
  useToast, friendlyError,
} from '../components/ui'
import { fmtDateTime } from '../utils/format'

const METRIC_LABELS = {
  cpu_utilization: 'CPU utilisation',
  memory_utilization: 'Memory utilisation',
  uptime: 'Uptime',
}

export default function Alerts() {
  const [activeAlerts, setActiveAlerts] = useState([])
  const [allAlerts, setAllAlerts] = useState([])
  const [rules, setRules] = useState([])
  const [devices, setDevices] = useState([])
  const [tab, setTab] = useState('active')
  const [search, setSearch] = useState('')
  const [showRuleModal, setShowRuleModal] = useState(false)
  const [ruleForm, setRuleForm] = useState({
    metric_name: 'cpu_utilization', operator: '>', threshold: 90, severity: 'warning',
  })
  const [ruleError, setRuleError] = useState('')
  const [savingRule, setSavingRule] = useState(false)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(false)
  const [confirm, setConfirm] = useState(null)
  const [busy, setBusy] = useState(false)
  const { alerts: realtimeAlerts } = useRealtime()
  const { groups, value: groupFilter, setValue: setGroupFilter, scopeIds } = useGroupScope('nms_alerts_group')
  const navigate = useNavigate()
  const toast = useToast()

  const loadActive = () => api.get('/alerts/active').then((r) => setActiveAlerts(r.data))
  const loadAll = () => api.get('/alerts/all').then((r) => setAllAlerts(r.data))
  const loadRules = () => api.get('/alerts/rules').then((r) => setRules(r.data))

  const loadEverything = useCallback(() => {
    setLoading(true)
    setLoadError(false)
    Promise.all([
      loadActive(),
      loadAll(),
      loadRules(),
      api.get('/devices').then((r) => setDevices(r.data)).catch(() => {}),
    ])
      .catch(() => setLoadError(true))
      .finally(() => setLoading(false))
  }, [])

  useEffect(() => { loadEverything() }, [loadEverything])
  useEffect(() => { loadActive().catch(() => {}) }, [realtimeAlerts])

  const nameOfDevice = useCallback((id) => {
    const d = devices.find((x) => x.id === id)
    return d ? deviceName(d) : (id ? `Device #${id}` : null)
  }, [devices])

  const acknowledge = async (alert) => {
    try {
      await api.post(`/alerts/acknowledge/${alert.id}`)
      toast.success('Alert acknowledged')
      loadActive().catch(() => {}); loadAll().catch(() => {})
    } catch (err) {
      toast.error('Unable to acknowledge alert', friendlyError(err))
    }
  }

  const runConfirm = async () => {
    if (!confirm) return
    setBusy(true)
    try {
      await confirm.action()
      toast.success(confirm.successTitle)
      setConfirm(null)
      if (confirm.kind === 'rule') loadRules().catch(() => {})
      else { loadActive().catch(() => {}); loadAll().catch(() => {}) }
    } catch (err) {
      toast.error(confirm.errorTitle, friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  const addRule = async (e) => {
    e?.preventDefault()
    setRuleError('')
    setSavingRule(true)
    try {
      await api.post('/alerts/rules', ruleForm)
      setShowRuleModal(false)
      loadRules().catch(() => {})
      toast.success('Alert rule created', `${METRIC_LABELS[ruleForm.metric_name] || ruleForm.metric_name} ${ruleForm.operator} ${ruleForm.threshold}`)
    } catch (err) {
      setRuleError(friendlyError(err, 'The alert rule could not be created.'))
    } finally {
      setSavingRule(false)
    }
  }

  const sourceAlerts = useMemo(() => {
    const list = tab === 'active' ? activeAlerts : allAlerts
    return scopeIds ? list.filter((a) => scopeIds.has(a.device_id)) : list
  }, [tab, activeAlerts, allAlerts, scopeIds])
  const displayAlerts = useMemo(() => {
    if (!search.trim()) return sourceAlerts
    const q = search.toLowerCase()
    return sourceAlerts.filter((a) =>
      (a.message || '').toLowerCase().includes(q) ||
      (a.severity || '').toLowerCase().includes(q) ||
      String(nameOfDevice(a.device_id) || '').toLowerCase().includes(q)
    )
  }, [sourceAlerts, search, nameOfDevice])

  const openCount = activeAlerts.filter((a) => !a.resolved_at).length

  return (
    <>
      <div className="anim-fade-up">
        <PageHeader
          title="Alert centre"
          subtitle="Threshold breaches raised by the poller, and the rules that generate them"
          actions={
            tab === 'rules'
              ? <Button variant="primary" icon={Plus} onClick={() => setShowRuleModal(true)}>Add rule</Button>
              : null
          }
        />

        <Tabs
          ariaLabel="Alert views"
          value={tab}
          onChange={setTab}
          className="mb-4"
          items={[
            { key: 'active', label: 'Active', icon: Bell, count: activeAlerts.length },
            { key: 'all', label: 'History', icon: ShieldAlert, count: allAlerts.length },
            { key: 'rules', label: 'Rules', icon: SlidersHorizontal, count: rules.length },
          ]}
        />

        {tab !== 'rules' ? (
          <>
            <TableToolbar>
              <SearchInput
                value={search}
                onChange={setSearch}
                placeholder="Search alerts by message, device or severity…"
                className="flex-1 min-w-[240px] max-w-md"
              />
              <GroupSelect groups={groups} value={groupFilter} onChange={setGroupFilter} hideWhenEmpty />
              {openCount > 0 && tab === 'active' && (
                <span className="ml-auto">
                  <StatusBadge status="open" label={`${openCount} unresolved`} />
                </span>
              )}
            </TableToolbar>

            <TableContainer attached maxHeight="calc(100vh - 340px)">
              {loading ? (
                <TableSkeleton rows={7} columns={6} />
              ) : loadError ? (
                <ErrorState
                  title="Unable to load alerts"
                  description="The alert history could not be retrieved. Please retry."
                  onRetry={loadEverything}
                />
              ) : (
                <table className="ui-table">
                  <thead>
                    <tr>
                      <th style={{ width: 110 }} scope="col">Severity</th>
                      <th scope="col">Device</th>
                      <th scope="col">Message</th>
                      <th style={{ width: 190 }} scope="col">Triggered</th>
                      <th style={{ width: 110 }} scope="col">State</th>
                      <th className="ui-cell-actions" scope="col">Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {displayAlerts.length === 0 ? (
                      <tr>
                        <td colSpan={6} style={{ height: 'auto' }}>
                          <EmptyState
                            icon={search.trim() ? ShieldAlert : CheckCircle2}
                            title={
                              search.trim()
                                ? 'No alerts match your search'
                                : tab === 'active' ? 'No active alerts' : 'No alert history'
                            }
                            description={
                              search.trim()
                                ? 'No alerts match the current search term.'
                                : tab === 'active'
                                  ? 'Every monitored metric is currently within its configured thresholds.'
                                  : 'No alerts have been raised yet. Rules you define appear under the Rules tab.'
                            }
                            action={search.trim()
                              ? <Button size="sm" onClick={() => setSearch('')}>Clear search</Button>
                              : tab === 'active'
                                ? null
                                : <Button size="sm" icon={Plus} onClick={() => { setTab('rules'); setShowRuleModal(true) }}>
                                    Create a rule
                                  </Button>}
                          />
                        </td>
                      </tr>
                    ) : displayAlerts.map((a) => {
                      const resolved = Boolean(a.resolved_at)
                      return (
                        <tr
                          key={a.id}
                          style={!resolved
                            ? { boxShadow: 'inset 3px 0 0 var(--danger)' }
                            : undefined}
                        >
                          <td><StatusBadge status={a.severity} /></td>
                          <td>
                            {a.device_id ? (
                              <button
                                type="button"
                                className="text-[12.5px] font-medium"
                                style={{ color: 'var(--accent-text)', background: 'none', border: 0, cursor: 'pointer' }}
                                onClick={() => navigate(`/inventory/${a.device_id}`)}
                              >
                                {nameOfDevice(a.device_id)}
                              </button>
                            ) : <Value>{null}</Value>}
                          </td>
                          <td className="ui-cell-primary" style={{ maxWidth: 420 }}>
                            <span className="block truncate" title={a.message}><Value>{a.message}</Value></span>
                          </td>
                          <td className="ui-num">{fmtDateTime(a.triggered_at)}</td>
                          <td><StatusBadge status={resolved ? 'resolved' : 'open'} /></td>
                          <td className="ui-cell-actions">
                            <span className="inline-flex items-center gap-1 justify-end">
                              {!resolved && (
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  icon={CheckCircle2}
                                  onClick={() => acknowledge(a)}
                                  style={{ color: 'var(--success)' }}
                                >
                                  Acknowledge
                                </Button>
                              )}
                              <span className="ui-row-action">
                                <ActionMenu
                                  label="Alert actions"
                                  items={[{
                                    label: 'Delete alert',
                                    icon: Trash2,
                                    danger: true,
                                    onSelect: () => setConfirm({
                                      kind: 'alert',
                                      title: 'Delete alert',
                                      message: 'This alert record will be permanently removed from the history.',
                                      confirmLabel: 'Delete alert',
                                      successTitle: 'Alert deleted',
                                      errorTitle: 'Unable to delete alert',
                                      action: () => api.delete(`/alerts/${a.id}`),
                                    }),
                                  }]}
                                />
                              </span>
                            </span>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              )}
              <TableFooter
                left={loading ? 'Loading…' : `Showing ${displayAlerts.length} of ${sourceAlerts.length} alert${sourceAlerts.length !== 1 ? 's' : ''}`}
              />
            </TableContainer>
          </>
        ) : (
          <TableContainer maxHeight="calc(100vh - 300px)">
            {loading ? (
              <TableSkeleton rows={5} columns={4} />
            ) : loadError ? (
              <ErrorState
                title="Unable to load alert rules"
                description="The rule set could not be retrieved. Please retry."
                onRetry={loadEverything}
              />
            ) : (
              <table className="ui-table">
                <thead>
                  <tr>
                    <th scope="col">Metric</th>
                    <th scope="col">Condition</th>
                    <th style={{ width: 130 }} scope="col">Severity</th>
                    <th className="ui-cell-actions" scope="col">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {rules.length === 0 ? (
                    <tr>
                      <td colSpan={4} style={{ height: 'auto' }}>
                        <EmptyState
                          icon={SlidersHorizontal}
                          title="No alert rules defined"
                          description="Rules evaluate polled metrics and raise alerts when a threshold is crossed."
                          action={
                            <Button variant="primary" size="sm" icon={Plus} onClick={() => setShowRuleModal(true)}>
                              Add rule
                            </Button>
                          }
                        />
                      </td>
                    </tr>
                  ) : rules.map((r) => (
                    <tr key={r.id}>
                      <td className="ui-cell-primary">{METRIC_LABELS[r.metric_name] || r.metric_name}</td>
                      <td className="ui-cell-mono ui-num">{r.operator} {r.threshold}</td>
                      <td><StatusBadge status={r.severity} /></td>
                      <td className="ui-cell-actions">
                        <span className="ui-row-action inline-flex">
                          <ActionMenu
                            label="Rule actions"
                            items={[{
                              label: 'Delete rule',
                              icon: Trash2,
                              danger: true,
                              onSelect: () => setConfirm({
                                kind: 'rule',
                                title: 'Delete alert rule',
                                message: `The rule "${METRIC_LABELS[r.metric_name] || r.metric_name} ${r.operator} ${r.threshold}" will stop generating alerts.`,
                                confirmLabel: 'Delete rule',
                                successTitle: 'Alert rule deleted',
                                errorTitle: 'Unable to delete rule',
                                action: () => api.delete(`/alerts/rules/${r.id}`),
                              }),
                            }]}
                          />
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <TableFooter left={loading ? 'Loading…' : `${rules.length} rule${rules.length !== 1 ? 's' : ''} defined`} />
          </TableContainer>
        )}
      </div>

      <Modal
        open={showRuleModal}
        onClose={() => { setShowRuleModal(false); setRuleError('') }}
        title="New alert rule"
        description="Raise an alert when a polled metric crosses this threshold."
        icon={SlidersHorizontal}
        size="sm"
        footer={
          <>
            <Button variant="ghost" onClick={() => setShowRuleModal(false)}>Cancel</Button>
            <Button variant="primary" onClick={addRule} loading={savingRule}>Create rule</Button>
          </>
        }
      >
        <form onSubmit={addRule} className="space-y-4">
          {ruleError && <Callout tone="danger">{ruleError}</Callout>}

          <SelectField
            label="Metric"
            required
            value={ruleForm.metric_name}
            onChange={(e) => setRuleForm({ ...ruleForm, metric_name: e.target.value })}
          >
            <option value="cpu_utilization">CPU utilisation</option>
            <option value="memory_utilization">Memory utilisation</option>
            <option value="uptime">Uptime</option>
          </SelectField>

          <div className="grid grid-cols-2 gap-3">
            <SelectField
              label="Operator"
              required
              value={ruleForm.operator}
              onChange={(e) => setRuleForm({ ...ruleForm, operator: e.target.value })}
            >
              <option value=">">Greater than</option>
              <option value=">=">Greater or equal</option>
              <option value="<">Less than</option>
              <option value="<=">Less or equal</option>
            </SelectField>
            <TextField
              label="Threshold"
              required
              type="number"
              step="any"
              value={ruleForm.threshold}
              onChange={(e) => setRuleForm({ ...ruleForm, threshold: parseFloat(e.target.value) })}
            />
          </div>

          <SelectField
            label="Severity"
            required
            value={ruleForm.severity}
            onChange={(e) => setRuleForm({ ...ruleForm, severity: e.target.value })}
            help="Critical alerts surface in the banner and on the dashboard first."
          >
            <option value="critical">Critical</option>
            <option value="warning">Warning</option>
            <option value="info">Info</option>
          </SelectField>

          <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
        </form>
      </Modal>

      <ConfirmDialog
        open={Boolean(confirm)}
        onClose={() => setConfirm(null)}
        onConfirm={runConfirm}
        loading={busy}
        icon={Trash2}
        title={confirm?.title}
        confirmLabel={confirm?.confirmLabel}
        message={confirm?.message}
      />
    </>
  )
}

import { useCallback, useEffect, useMemo, useState } from 'react'
import { Pencil, RefreshCw, Zap } from 'lucide-react'
import api from '../../api'
import { useAuth } from '../../context/AuthContext'
import {
  Button, Card, CardHeader, EmptyState, ErrorState, IconButton, PanelSkeleton,
  SearchInput, Tag, friendlyError, useToast,
} from '../ui'
import PolicyDialog from './PolicyDialog'
import {
  COMPONENT_LABEL, currentFrom, fmtInterval, fmtIst, useOwnPolicies, usePollingMeta,
} from './polling'

const SCOPE_NOUN = {
  global: 'every device', critical: 'critical devices', group: 'this group',
  branch: 'this branch', device: 'this device',
}

function SourceTag({ row }) {
  if (!row.polled) return <Tag tone="warning">Not polled</Tag>
  const own = row.own_policy_id && row.source.policy_id === row.own_policy_id
  return <Tag tone={own ? 'accent' : 'neutral'}>{own ? 'Set here' : row.source.label}</Tag>
}

function Schedule({ row }) {
  if (!row.profile_name) return <span style={{ color: 'var(--text-muted)' }}>—</span>
  return (
    <span className="text-xs">
      {row.profile_name}{row.window ? ` · ${row.window}` : ' · outside windows'}
      {row.next_change && (
        <span className="block" style={{ color: 'var(--text-muted)' }}>
          changes {fmtIst(row.next_change)}
        </span>
      )}
    </span>
  )
}

/**
 * Polling for one scope: what each component polls at now and where that
 * comes from, with an editor per row. For a device, also its interfaces and
 * mounts, the live job status and "Poll now".
 */
export default function PollingPanel({ scopeType, scopeId, label }) {
  const { user } = useAuth()
  const toast = useToast()
  const { limits, profiles } = usePollingMeta()
  const own = useOwnPolicies(scopeType, scopeId)
  const [data, setData] = useState(null)
  const [status, setStatus] = useState(null)
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)
  const [selected, setSelected] = useState(new Set())
  const [filter, setFilter] = useState('')
  const [polling, setPolling] = useState(false)

  const isDevice = scopeType === 'device'
  const canEdit = isDevice
    ? ['admin', 'operator'].includes(user?.role)
    : user?.role === 'admin' && !user?.restricted

  const load = useCallback(async () => {
    try {
      const params = isDevice ? { device_id: scopeId } : { scope_type: scopeType, scope_id: scopeId ?? undefined }
      const [eff] = await Promise.all([api.get('/polling/effective', { params }), own.reload()])
      setData(eff.data)
      setError(null)
      if (isDevice) {
        api.get('/polling/status', { params: { device_id: scopeId } })
          .then((r) => setStatus(r.data)).catch(() => setStatus(null))
      }
    } catch (err) {
      setError(friendlyError(err, 'The polling settings could not be loaded.'))
    }
  }, [isDevice, scopeId, scopeType, own.reload]) // eslint-disable-line react-hooks/exhaustive-deps

  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const effByComponent = useMemo(
    () => Object.fromEntries((data?.components || []).map((c) => [c.component, c])), [data])

  const openEditor = (component, targetName = null) => {
    const policy = own.byKey.get(`${component}|${targetName || ''}`)
    const eff = targetName
      ? data.targets?.[component]?.find((t) => t.target === targetName)
      : effByComponent[component]
    setEditing({
      title: `${COMPONENT_LABEL[component]}${targetName ? ` · ${targetName}` : ''}`,
      subject: `Polling for ${label || SCOPE_NOUN[scopeType]}`,
      target: {
        scope_type: scopeType,
        scope_id: scopeId ?? null,
        component,
        ...(targetName ? { target: targetName } : {}),
      },
      current: currentFrom(policy, policy ? null : eff),
      canInherit: true,
    })
  }

  const openBulk = (component) => {
    setEditing({
      title: `${COMPONENT_LABEL[component]} · ${selected.size} selected`,
      subject: `Polling for ${[...selected].slice(0, 4).join(', ')}${selected.size > 4 ? '…' : ''}`,
      bulk: { device_ids: [scopeId], targets: [...selected], component },
      current: { mode: 'inherit' },
      canInherit: true,
    })
  }

  const pollNow = async () => {
    setPolling(true)
    try {
      await api.post(`/polling/devices/${scopeId}/poll-now`)
      toast.success('Polling now. Results arrive within a few seconds.')
      setTimeout(load, 5000)
    } catch (err) {
      toast.error(friendlyError(err, 'Could not start a poll.'))
    } finally {
      setPolling(false)
    }
  }

  if (error) return <ErrorState title="Polling" description={error} onRetry={load} />
  if (!data) return <PanelSkeleton rows={7} />

  const allPolicy = own.byKey.get('all|')

  return (
    <div className="space-y-4">
      <Card className="p-4">
        <CardHeader
          title="Collection schedule"
          action={(
            <div className="flex gap-2">
              <IconButton icon={RefreshCw} label="Refresh" onClick={load} />
              {isDevice && canEdit && (
                <Button size="sm" icon={Zap} loading={polling} onClick={pollNow}>Poll now</Button>
              )}
            </div>
          )}
        />
        <p className="text-xs mt-1 mb-3" style={{ color: 'var(--text-muted)' }}>
          The closest setting wins: interface, device, branch, group, critical devices, global,
          then the built-in default. Times are IST.
        </p>
        <div className="overflow-x-auto">
          <table className="ui-table w-full">
            <thead>
              <tr>
                <th>What</th><th>Polls every</th><th>From</th><th>Schedule</th>
                {canEdit && <th aria-label="Edit" />}
              </tr>
            </thead>
            <tbody>
              <tr>
                <td><strong>All components</strong></td>
                <td colSpan={3} className="text-xs" style={{ color: 'var(--text-muted)' }}>
                  {allPolicy
                    ? `Set here: ${!allPolicy.enabled ? 'not polled (except availability)'
                      : allPolicy.profile_id ? `profile “${profiles.find((p) => p.id === allPolicy.profile_id)?.name || allPolicy.profile_id}”`
                        : fmtInterval(allPolicy.interval_seconds)}. A component set separately below wins.`
                    : `Nothing set for ${SCOPE_NOUN[scopeType]} as a whole.`}
                </td>
                {canEdit && (
                  <td className="text-right">
                    <IconButton icon={Pencil} label="Edit all components" onClick={() => openEditor('all')} />
                  </td>
                )}
              </tr>
              {data.components.map((row) => (
                <tr key={row.component}>
                  <td>{COMPONENT_LABEL[row.component]}</td>
                  <td className="ui-num">{fmtInterval(row.interval)}</td>
                  <td><SourceTag row={row} /></td>
                  <td><Schedule row={row} /></td>
                  {canEdit && (
                    <td className="text-right">
                      <IconButton icon={Pencil} label={`Edit ${COMPONENT_LABEL[row.component]}`}
                                  onClick={() => openEditor(row.component)} />
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      {isDevice && ['interfaces', 'storage'].map((component) => {
        const rows = (data.targets?.[component] || [])
          .filter((t) => !filter || t.target.toLowerCase().includes(filter.toLowerCase()))
        const all = data.targets?.[component] || []
        const noun = component === 'interfaces' ? 'interface' : 'mount'
        const picked = [...selected].filter((s) => all.some((t) => t.target === s))
        return (
          <Card key={component} className="p-4">
            <CardHeader
              title={`${component === 'interfaces' ? 'Interfaces' : 'Storage'} (${all.length})`}
              action={canEdit && picked.length > 0 && (
                <Button size="sm" onClick={() => openBulk(component)}>
                  Set polling for {picked.length} {noun}{picked.length === 1 ? '' : 's'}…
                </Button>
              )}
            />
            {all.length === 0 ? (
              <EmptyState title={`No ${noun}s reported yet`}
                          description="They appear here after the first successful poll." />
            ) : (
              <>
                {component === 'interfaces' && all.length > 8 && (
                  <div className="my-2 max-w-xs">
                    <SearchInput value={filter} onChange={setFilter} placeholder="Filter interfaces" />
                  </div>
                )}
                <div className="overflow-x-auto max-h-96">
                  <table className="ui-table w-full">
                    <thead>
                      <tr>
                        {canEdit && <th style={{ width: 32 }} aria-label="Select" />}
                        <th>{noun === 'interface' ? 'Interface' : 'Mount'}</th>
                        <th>Polls every</th><th>From</th><th>Schedule</th>
                        {canEdit && <th aria-label="Edit" />}
                      </tr>
                    </thead>
                    <tbody>
                      {rows.map((row) => (
                        <tr key={row.target}>
                          {canEdit && (
                            <td>
                              <input type="checkbox" aria-label={`Select ${row.target}`}
                                     checked={selected.has(row.target)}
                                     onChange={() => setSelected((s) => {
                                       const n = new Set(s)
                                       if (n.has(row.target)) n.delete(row.target); else n.add(row.target)
                                       return n
                                     })} />
                            </td>
                          )}
                          <td className="font-mono text-xs">{row.target}</td>
                          <td className="ui-num">{fmtInterval(row.interval)}</td>
                          <td><SourceTag row={row} /></td>
                          <td><Schedule row={row} /></td>
                          {canEdit && (
                            <td className="text-right">
                              <IconButton icon={Pencil} label={`Edit ${row.target}`}
                                          onClick={() => openEditor(component, row.target)} />
                            </td>
                          )}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </Card>
        )
      })}

      {isDevice && (
        <Card className="p-4">
          <CardHeader title="Poller jobs" />
          {!status?.jobs?.length ? (
            <p className="text-sm mt-2" style={{ color: 'var(--text-muted)' }}>
              {status?.scheduler ? 'No jobs reported for this device yet.' : 'The poller has not reported its status.'}
            </p>
          ) : (
            <div className="overflow-x-auto mt-2">
              <table className="ui-table w-full">
                <thead>
                  <tr><th>Job</th><th>Every</th><th>Last run</th><th>Result</th><th>Took</th><th>Next run</th></tr>
                </thead>
                <tbody>
                  {status.jobs.map((j) => (
                    <tr key={j.label}>
                      <td className="text-xs">
                        {COMPONENT_LABEL[j.component] || j.component}
                        <span className="block font-mono" style={{ color: 'var(--text-muted)' }}>
                          {j.targets ? j.targets.join(', ') : j.exclude?.length ? `all but ${j.exclude.length}` : 'all'}
                        </span>
                      </td>
                      <td className="ui-num">{fmtInterval(j.interval)}</td>
                      <td className="text-xs">{fmtIst(j.last_run)}</td>
                      <td>
                        {j.error
                          ? <Tag tone="danger" title={j.error}>Failed</Tag>
                          : j.last_run
                            ? <Tag tone="success">OK{j.method ? ` · ${j.method}` : ''}</Tag>
                            : j.skipped ? <Tag tone="warning">Skipped</Tag> : '—'}
                        {j.overruns > 0 && (
                          <Tag tone="warning" className="ml-1" title="Runs skipped because the previous one was still going">
                            {j.overruns} overrun{j.overruns === 1 ? '' : 's'}
                          </Tag>
                        )}
                      </td>
                      <td className="ui-num text-xs">{j.duration_ms != null ? `${j.duration_ms} ms` : '—'}</td>
                      <td className="text-xs">{fmtIst(j.next_run)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}

      {editing && (
        <PolicyDialog
          open
          onClose={() => setEditing(null)}
          onSaved={() => { setSelected(new Set()); load() }}
          limits={limits}
          profiles={profiles}
          {...editing}
        />
      )}
    </div>
  )
}

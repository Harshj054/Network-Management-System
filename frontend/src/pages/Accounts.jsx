import { useCallback, useEffect, useMemo, useState } from 'react'
import { KeyRound, UserPlus, Users, ShieldCheck, ExternalLink } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import NewAccountDialog from '../components/subnets/NewAccountDialog'
import { fmtRelative } from '../utils/format'
import {
  ActionMenu, Button, ConfirmDialog, EmptyState, ErrorState, Modal, PageHeader,
  PasswordField, SearchInput, SelectField, StatusBadge, TableContainer,
  TableFooter, TableSkeleton, TableToolbar, Tag, useToast, friendlyError,
} from '../components/ui'

const ROLES = [
  { key: 'admin', label: 'Admin' },
  { key: 'operator', label: 'Operator' },
  { key: 'auditor', label: 'Auditor' },
]
const STATUSES = [
  { key: 'all', label: 'Any status' },
  { key: 'active', label: 'Active' },
  { key: 'disabled', label: 'Disabled' },
]

function toLocalInput(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function fmtDate(value) {
  return value ? new Date(value).toLocaleString() : '—'
}

export default function Accounts() {
  const [params] = useSearchParams()
  const { user: me } = useAuth()
  const toast = useToast()
  const [users, setUsers] = useState([])
  const [groups, setGroups] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [search, setSearch] = useState('')
  const [roleFilter, setRoleFilter] = useState('all')
  const [statusFilter, setStatusFilter] = useState('all')
  const [groupFilter, setGroupFilter] = useState(() => params.get('group') || 'all')
  const [selected, setSelected] = useState(new Set())
  const [busy, setBusy] = useState(false)
  const [creating, setCreating] = useState(false)
  const [detailId, setDetailId] = useState(null)
  const [resetting, setResetting] = useState(null)
  const [password, setPassword] = useState('')
  const [resetError, setResetError] = useState('')
  const [granting, setGranting] = useState(false)
  const [grantGroup, setGrantGroup] = useState('')
  const [grantBranches, setGrantBranches] = useState([])
  const [grantLevel, setGrantLevel] = useState('view')
  const [grantBranch, setGrantBranch] = useState('')
  const [grantExpires, setGrantExpires] = useState('')
  const [revoking, setRevoking] = useState(null)

  const load = useCallback(async () => {
    try {
      const [accounts, groupList] = await Promise.all([
        api.get('/users/accounts'),
        api.get('/subnet-groups'),
      ])
      setUsers(accounts.data)
      setGroups(groupList.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'The accounts could not be loaded.'))
    } finally {
      setLoading(false)
    }
  }, [])

  // Fetch on mount. `load` sets state only after awaiting.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const detail = users.find((u) => u.id === detailId) || null
  const shown = useMemo(() => {
    const q = search.trim().toLowerCase()
    return users.filter((u) => {
      if (q && !u.username.toLowerCase().includes(q)) return false
      if (roleFilter !== 'all' && u.role !== roleFilter) return false
      if (statusFilter !== 'all' && (u.is_active ? 'active' : 'disabled') !== statusFilter) return false
      if (groupFilter !== 'all' && !u.grants.some((g) => String(g.group_id) === groupFilter || g.group_name === groupFilter)) return false
      return true
    })
  }, [users, search, roleFilter, statusFilter, groupFilter])

  const update = async (account, body, done) => {
    try {
      const res = await api.put(`/users/${account.id}`, body)
      setUsers((list) => list.map((u) => (u.id === account.id ? { ...u, ...res.data } : u)))
      toast.success(done)
      await load()
    } catch (err) {
      toast.error(`Could not update ${account.username}`, friendlyError(err))
    }
  }

  const setActive = async (ids, isActive) => {
    const list = [...ids]
    if (list.length === 0) return
    setBusy(true)
    try {
      const res = await api.post('/users/bulk-active', { user_ids: list, is_active: isActive })
      toast.success(`${res.data.updated} account${res.data.updated === 1 ? '' : 's'} ${isActive ? 'enabled' : 'disabled'}`)
      setSelected(new Set())
      await load()
    } catch (err) {
      toast.error('Could not update accounts', friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  const reset = async (e) => {
    e.preventDefault()
    setBusy(true)
    try {
      await api.post(`/users/${resetting.id}/reset-password`, { new_password: password })
      toast.success(`Password reset for ${resetting.username}`, 'They must choose a new one at their next sign-in.')
      setResetting(null)
      setPassword('')
      await load()
    } catch (err) {
      setResetError(friendlyError(err, 'The password could not be reset.'))
    } finally {
      setBusy(false)
    }
  }

  const chooseGrantGroup = async (groupId) => {
    setGrantGroup(groupId)
    setGrantBranch('')
    setGrantBranches([])
    if (!groupId) return
    try {
      const res = await api.get(`/subnet-groups/${groupId}`)
      setGrantBranches(res.data.branches || [])
    } catch { /* the form still works without a branch */ }
  }

  const submitGrant = async (e) => {
    e.preventDefault()
    if (!detail || !grantGroup) return
    setBusy(true)
    try {
      await api.post(`/subnet-groups/${grantGroup}/users`, {
        user_id: detail.id,
        access_level: grantLevel,
        branch_id: grantBranch ? Number(grantBranch) : null,
        expires_at: grantExpires ? new Date(grantExpires).toISOString() : null,
      })
      toast.success('Access granted', `${detail.username} can now reach that group.`)
      setGranting(false)
      setGrantGroup(''); setGrantBranch(''); setGrantExpires(''); setGrantLevel('view')
      await load()
    } catch (err) {
      toast.error('Could not grant access', friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  const revoke = async () => {
    try {
      await api.delete(`/subnet-groups/${revoking.group_id}/users/${revoking.user_id}`)
      toast.success('Access revoked', `${revoking.group_name} was removed from this account.`)
      setRevoking(null)
      await load()
    } catch (err) {
      toast.error('Could not revoke access', friendlyError(err))
    }
  }

  const toggle = (id) => setSelected((s) => {
    const next = new Set(s)
    if (next.has(id)) next.delete(id); else next.add(id)
    return next
  })

  if (error) return <ErrorState title="Unable to load accounts" description={error} onRetry={load} />

  return (
    <div className="anim-fade-up flex flex-col flex-1 min-h-0">
      <PageHeader
        title="Accounts"
        subtitle="Every account that can sign in to the NMS, with its group access."
        actions={(
          <Button variant="primary" size="sm" icon={UserPlus} onClick={() => setCreating(true)}>
            New account
          </Button>
        )}
        className="shrink-0"
      />
      <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
        <div className="ui-meta">
          {selected.size > 0 && (
            <span className="flex flex-wrap items-center gap-2">
              <strong>{selected.size}</strong> selected
              <Button size="sm" variant="ghost" loading={busy} onClick={() => setActive(selected, true)}>Enable</Button>
              <Button size="sm" variant="danger" loading={busy} onClick={() => setActive(selected, false)}>Disable</Button>
              <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>Clear</Button>
            </span>
          )}
        </div>
      </div>

      <TableToolbar>
        <SearchInput
          value={search}
          onChange={setSearch}
          placeholder="Search accounts…"
          className="flex-1 min-w-[220px] max-w-md"
        />
        <SelectField value={roleFilter} onChange={(e) => setRoleFilter(e.target.value)} className="w-[150px]">
          <option value="all">Any role</option>
          {ROLES.map((r) => <option key={r.key} value={r.key}>{r.label}</option>)}
        </SelectField>
        <SelectField value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} className="w-[150px]">
          {STATUSES.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
        </SelectField>
        <SelectField value={groupFilter} onChange={(e) => setGroupFilter(e.target.value)} className="w-[190px]">
          <option value="all">Any group</option>
          {groups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
        </SelectField>
      </TableToolbar>

      <TableContainer attached fill>
        {loading ? <TableSkeleton rows={6} columns={9} /> : shown.length === 0 ? (
          <EmptyState icon={Users} title="No accounts match" description="Try a different search or filter." />
        ) : (
          <table className="ui-table">
            <thead>
              <tr>
                <th style={{ width: 40 }} scope="col"><span className="sr-only">Select</span></th>
                <th scope="col">Account</th>
                <th scope="col">Role</th>
                <th scope="col">Status</th>
                <th scope="col">Can see</th>
                <th scope="col">Groups</th>
                <th scope="col">Last login</th>
                <th scope="col">Password</th>
                <th className="ui-cell-actions" scope="col"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {shown.map((u) => {
                const self = u.id === me?.id
                const admin = u.role === 'admin'
                const limited = !admin && u.device_scope === 'groups'
                return (
                  <tr key={u.id} onClick={() => setDetailId(u.id)} style={{ cursor: 'pointer' }}>
                    <td onClick={(e) => e.stopPropagation()}>
                      <input
                        type="checkbox"
                        className="ui-check"
                        checked={selected.has(u.id)}
                        disabled={self}
                        onChange={() => toggle(u.id)}
                        aria-label={`Select ${u.username}`}
                      />
                    </td>
                    <td className="ui-cell-primary">{u.username}{self ? ' (you)' : ''}</td>
                    <td><Tag>{ROLES.find((r) => r.key === u.role)?.label || u.role}</Tag></td>
                    <td><StatusBadge status={u.is_active ? 'active' : 'disabled'} label={u.is_active ? 'Active' : 'Disabled'} /></td>
                    <td>{limited ? 'Its groups only' : 'All devices'}</td>
                    <td className="truncate" style={{ maxWidth: 240 }} title={u.groups.join(', ') || undefined}>
                      {u.groups.length ? u.groups.join(', ') : <span className="ui-meta">None</span>}
                    </td>
                    <td><span className="ui-meta">{u.last_login ? fmtRelative(u.last_login) : 'Never'}</span></td>
                    <td>{u.must_change_password ? 'Must change' : 'Set'}</td>
                    <td className="ui-cell-actions" onClick={(e) => e.stopPropagation()}>
                      <span className="ui-row-action">
                        <ActionMenu
                          label={`Actions for ${u.username}`}
                          items={[
                            { label: 'View details', icon: ExternalLink, onSelect: () => setDetailId(u.id) },
                            ...ROLES.filter((r) => r.key !== u.role && !self).map((r) => ({
                              label: `Make ${r.label.toLowerCase()}`,
                              onSelect: () => update(u, { role: r.key }, `${u.username} is now ${r.label.toLowerCase()}`),
                            })),
                            ...(!admin ? [{
                              label: limited ? 'Let them see all devices' : 'Limit them to their groups',
                              separatorBefore: true,
                              onSelect: () => update(
                                u,
                                { device_scope: limited ? 'all' : 'groups' },
                                limited ? `${u.username} can now see all devices` : `${u.username} is limited to their groups`,
                              ),
                            }] : []),
                            ...(!self ? [{
                              label: 'Reset password',
                              icon: KeyRound,
                              separatorBefore: true,
                              onSelect: () => { setResetError(''); setPassword(''); setResetting(u) },
                            }, {
                              label: u.is_active ? 'Disable account' : 'Enable account',
                              danger: u.is_active,
                              onSelect: () => update(u, { is_active: !u.is_active }, `${u.username} is ${u.is_active ? 'disabled' : 'enabled'}`),
                            }] : []),
                          ]}
                        />
                      </span>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
        {!loading && <TableFooter left={`${shown.length} of ${users.length} accounts`} />}
      </TableContainer>

      {creating && (
        <NewAccountDialog
          onClose={() => setCreating(false)}
          onCreated={async () => { setCreating(false); await load() }}
        />
      )}

      {resetting && (
        <Modal
          open
          onClose={() => setResetting(null)}
          title={`Reset password for ${resetting.username}`}
          description="Give them this temporary password. They must replace it at their next sign-in."
          size="sm"
          footer={(
            <>
              <Button variant="ghost" onClick={() => setResetting(null)}>Cancel</Button>
              <Button variant="primary" type="submit" form="reset-form" loading={busy} disabled={password.length < 8}>
                Reset password
              </Button>
            </>
          )}
        >
          <form id="reset-form" onSubmit={reset}>
            <PasswordField
              label="Temporary password"
              required
              minLength={8}
              maxLength={72}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="new-password"
              error={resetError || undefined}
            />
          </form>
        </Modal>
      )}

      {detail && (
        <Modal
          open
          onClose={() => { setDetailId(null); setGranting(false) }}
          size="xl"
          icon={ShieldCheck}
          title={detail.username}
          description={`${ROLES.find((r) => r.key === detail.role)?.label || detail.role} · ${detail.is_active ? 'Active' : 'Disabled'} · last login ${detail.last_login ? fmtRelative(detail.last_login) : 'never'}`}
          footer={<Button variant="ghost" onClick={() => { setDetailId(null); setGranting(false) }}>Close</Button>}
        >
          <div className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-3">
              <div><p className="ui-eyebrow">Can see</p><p>{detail.device_scope === 'groups' ? 'Its groups only' : 'All devices'}</p></div>
              <div><p className="ui-eyebrow">Password</p><p>{detail.must_change_password ? 'Must change at next sign-in' : 'Set by user'}</p></div>
              <div><p className="ui-eyebrow">Group grants</p><p>{detail.grants.length}</p></div>
            </div>

            <div className="flex justify-between items-center">
              <h3 className="ui-section-title m-0">Group access</h3>
              <Button size="sm" icon={UserPlus} onClick={() => setGranting((v) => !v)}>
                {granting ? 'Cancel' : 'Grant access'}
              </Button>
            </div>

            {granting && (
              <form onSubmit={submitGrant} className="grid gap-3 sm:grid-cols-2">
                <SelectField label="Group" required value={grantGroup} onChange={(e) => chooseGrantGroup(e.target.value)}>
                  <option value="">Choose a group…</option>
                  {groups.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
                </SelectField>
                <SelectField
                  label="Can"
                  value={grantLevel}
                  onChange={(e) => setGrantLevel(e.target.value)}
                  help={detail.role !== 'operator' ? 'This role can only be given view access.' : undefined}
                >
                  <option value="view">View</option>
                  <option value="operate" disabled={detail.role !== 'operator'}>Operate</option>
                </SelectField>
                <SelectField label="Limited to branch" value={grantBranch} onChange={(e) => setGrantBranch(e.target.value)}>
                  <option value="">Whole group</option>
                  {grantBranches.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                </SelectField>
                <div className="flex flex-col gap-1">
                  <label className="ui-label" htmlFor="grant-expires">Access ends</label>
                  <input
                    id="grant-expires"
                    type="datetime-local"
                    className="ui-input"
                    value={toLocalInput(grantExpires)}
                    onChange={(e) => setGrantExpires(e.target.value ? new Date(e.target.value).toISOString() : '')}
                  />
                </div>
                <div className="flex items-end">
                  <Button type="submit" variant="primary" loading={busy} disabled={!grantGroup}>Grant access</Button>
                </div>
              </form>
            )}

            {detail.grants.length === 0 ? (
              <EmptyState icon={Users} title="No group access" description="Grant a group to let this account see its devices." />
            ) : (
              <TableContainer maxHeight="280px">
                <table className="ui-table">
                  <thead>
                    <tr>
                      <th scope="col">Group</th>
                      <th scope="col">Access</th>
                      <th scope="col">Branch</th>
                      <th scope="col">Granted</th>
                      <th scope="col">Expires</th>
                      <th scope="col">Devices</th>
                      <th className="ui-cell-actions" scope="col"><span className="sr-only">Actions</span></th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.grants.map((g) => (
                      <tr key={`${g.group_id}-${g.branch_id ?? ''}`}>
                        <td className="ui-cell-primary"><Link to={`/groups/${g.group_id}`}>{g.group_name}</Link></td>
                        <td>{g.access_level}</td>
                        <td>{g.branch_name || 'Whole group'}</td>
                        <td className="ui-meta">{fmtDate(g.granted_at)}</td>
                        <td>
                          {g.expires_at
                            ? <StatusBadge status={g.expired ? 'disabled' : 'active'} label={g.expired ? 'Expired' : fmtDate(g.expires_at)} />
                            : <span className="ui-meta">No end date</span>}
                        </td>
                        <td className="ui-num">{g.device_count.toLocaleString()}</td>
                        <td className="ui-cell-actions">
                          <Button
                            size="sm"
                            variant="danger"
                            onClick={() => setRevoking({ ...g, user_id: detail.id })}
                          >
                            Revoke
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableContainer>
            )}
          </div>
        </Modal>
      )}

      <ConfirmDialog
        open={Boolean(revoking)}
        onClose={() => setRevoking(null)}
        onConfirm={revoke}
        title={`Revoke ${revoking?.group_name || 'group'} access?`}
        message={`${detail?.username || 'This account'} will lose access to ${revoking?.group_name || 'this group'}. The account itself stays.`}
        confirmLabel="Revoke access"
        tone="danger"
      />
    </div>
  )
}

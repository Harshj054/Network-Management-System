import { useCallback, useEffect, useMemo, useState } from 'react'
import { KeyRound, UserPlus, Users } from 'lucide-react'
import api from '../../api'
import NewAccountDialog from './NewAccountDialog'
import { useAuth } from '../../context/AuthContext'
import {
  ActionMenu, Button, ErrorState, Modal, PasswordField, SearchInput, StatusBadge, TableContainer,
  TableFooter, TableSkeleton, TableToolbar, Tag, EmptyState, friendlyError, useToast,
} from '../ui'

const ROLES = [
  { key: 'admin', label: 'Admin' },
  { key: 'operator', label: 'Operator' },
  { key: 'auditor', label: 'Auditor' },
]

/** Every account: role, what it can see, and whether it can sign in. */
export default function AccountsTab() {
  const { user: me } = useAuth()
  const toast = useToast()
  const [users, setUsers] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [search, setSearch] = useState('')
  const [resetting, setResetting] = useState(null)
  const [password, setPassword] = useState('')
  const [saving, setSaving] = useState(false)
  const [resetError, setResetError] = useState('')
  const [creating, setCreating] = useState(false)

  const load = useCallback(async () => {
    try {
      const res = await api.get('/users')
      setUsers(res.data)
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

  const shown = useMemo(() => {
    const q = search.trim().toLowerCase()
    return q ? users.filter((u) => u.username.toLowerCase().includes(q)) : users
  }, [users, search])

  const update = async (user, body, done) => {
    try {
      const res = await api.put(`/users/${user.id}`, body)
      setUsers((list) => list.map((u) => (u.id === user.id ? res.data : u)))
      toast.success(done)
    } catch (err) {
      toast.error(`Could not update ${user.username}`, friendlyError(err))
    }
  }

  const reset = async (e) => {
    e.preventDefault()
    setSaving(true)
    setResetError('')
    try {
      await api.post(`/users/${resetting.id}/reset-password`, { new_password: password })
      toast.success(`Password reset for ${resetting.username}`, 'They must choose a new one at their next sign-in.')
      setResetting(null)
      setPassword('')
      await load()
    } catch (err) {
      setResetError(friendlyError(err, 'The password could not be reset.'))
    } finally {
      setSaving(false)
    }
  }

  if (error) return <ErrorState title="Unable to load accounts" description={error} onRetry={load} />

  return (
    <>
      <TableToolbar>
        <SearchInput
          value={search}
          onChange={setSearch}
          placeholder="Search accounts…"
          className="flex-1 min-w-[220px] max-w-md"
        />
        <Button variant="primary" size="sm" icon={UserPlus} className="ml-auto" onClick={() => setCreating(true)}>
          New account
        </Button>
      </TableToolbar>

      <TableContainer attached maxHeight="calc(100vh - 320px)">
        {loading ? <TableSkeleton rows={6} columns={6} /> : shown.length === 0 ? (
          <EmptyState icon={Users} title="No accounts match your search" />
        ) : (
          <table className="ui-table">
            <thead>
              <tr>
                <th scope="col">Account</th>
                <th scope="col">Role</th>
                <th scope="col">Can see</th>
                <th scope="col">Groups</th>
                <th scope="col">Password</th>
                <th scope="col">Status</th>
                <th className="ui-cell-actions" scope="col"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {shown.map((u) => {
                const self = u.id === me?.id
                const byRole = u.role === 'admin'
                const limited = !byRole && u.device_scope === 'groups'
                return (
                  <tr key={u.id}>
                    <td className="ui-cell-primary">{u.username}{self ? ' (you)' : ''}</td>
                    <td><Tag>{ROLES.find((r) => r.key === u.role)?.label || u.role}</Tag></td>
                    <td>{limited ? 'Its groups only' : 'All devices'}</td>
                    <td className="truncate" style={{ maxWidth: 220 }} title={u.groups.join(', ') || undefined}>
                      {u.groups.length ? u.groups.join(', ') : <span className="ui-meta">None</span>}
                    </td>
                    <td>{u.must_change_password ? 'Must change at next sign-in' : 'Set'}</td>
                    <td>
                      <StatusBadge
                        status={u.is_active ? 'active' : 'disabled'}
                        label={u.is_active ? 'Active' : 'Disabled'}
                      />
                    </td>
                    <td className="ui-cell-actions">
                      <span className="ui-row-action">
                        <ActionMenu
                          label={`Actions for ${u.username}`}
                          items={[
                            ...ROLES.filter((r) => r.key !== u.role && !self).map((r) => ({
                              label: `Make ${r.label.toLowerCase()}`,
                              onSelect: () => update(u, { role: r.key }, `${u.username} is now ${r.label.toLowerCase()}`),
                            })),
                            ...(!byRole ? [{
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
                              onSelect: () => update(
                                u,
                                { is_active: !u.is_active },
                                u.is_active ? `${u.username} is disabled` : `${u.username} is enabled`,
                              ),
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
              <Button variant="primary" type="submit" form="reset-form" loading={saving} disabled={password.length < 8}>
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
    </>
  )
}

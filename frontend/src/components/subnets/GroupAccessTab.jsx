import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { ExternalLink, Pencil, ShieldCheck, Trash2, UserPlus, Users } from 'lucide-react'
import api from '../../api'
import {
  Button, Callout, Checkbox, ConfirmDialog, EmptyState, IconButton, Modal, SegmentedControl,
  SelectField, StatusBadge, TableContainer, Tag, TextField, friendlyError, useToast,
} from '../ui'
import { fmtDateTime } from '../../utils/format'

const ROLE_LABEL = { operator: 'Operator', admin: 'Admin', auditor: 'Auditor' }

/* <input type="datetime-local"> wants local time without a zone. */
function toLocalInput(iso) {
  if (!iso) return ''
  const d = new Date(iso)
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function branchChoices(branches) {
  const children = new Map()
  for (const b of branches) {
    const key = b.parent_id ?? null
    if (!children.has(key)) children.set(key, [])
    children.get(key).push(b)
  }
  const out = []
  const walk = (parent, depth) => {
    for (const b of children.get(parent) || []) {
      out.push({ ...b, depth })
      walk(b.id, depth + 1)
    }
  }
  walk(null, 0)
  return out
}

/* The access controls shared by adding and editing an account. */
function AccessFields({ canOperate, level, setLevel, branch, setBranch, expires, setExpires, choices, groupName }) {
  return (
    <div className="grid gap-3 sm:grid-cols-3">
      <SelectField
        label="Can"
        value={canOperate ? level : 'view'}
        onChange={(e) => setLevel(e.target.value)}
        disabled={!canOperate}
        help={canOperate ? undefined : 'An auditor\'s actions are set by its role.'}
      >
        <option value="operate">View and change</option>
        <option value="view">View only</option>
      </SelectField>
      <SelectField label="Limited to" value={branch} onChange={(e) => setBranch(e.target.value)}>
        <option value="">All of {groupName}</option>
        {choices.map((b) => (
          <option key={b.id} value={b.id}>{`${'  '.repeat(b.depth)}${b.name}`}</option>
        ))}
      </SelectField>
      <TextField
        label="Access ends"
        type="datetime-local"
        value={expires}
        onChange={(e) => setExpires(e.target.value)}
        help="Leave empty for no end date."
      />
    </div>
  )
}

/** Who can access this group, how much, and until when. */
export default function GroupAccessTab({ group, onChanged }) {
  const toast = useToast()
  const [accounts, setAccounts] = useState([])
  const [mode, setMode] = useState('new')
  const [username, setUsername] = useState('')
  const [role, setRole] = useState('auditor')
  const [userId, setUserId] = useState('')
  const [reset, setReset] = useState(false)
  const [level, setLevel] = useState('operate')
  const [branch, setBranch] = useState('')
  const [expires, setExpires] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [revoking, setRevoking] = useState(null)

  const [editing, setEditing] = useState(null)
  const [editLevel, setEditLevel] = useState('view')
  const [editBranch, setEditBranch] = useState('')
  const [editExpires, setEditExpires] = useState('')
  const [editSaving, setEditSaving] = useState(false)
  const [editError, setEditError] = useState('')

  useEffect(() => {
    api.get('/users').then((r) => setAccounts(r.data)).catch(() => {})
  }, [group.users.length])

  const granted = new Set(group.users.map((u) => u.id))
  // Admins see every device, so a grant would mean nothing for them.
  const grantable = accounts.filter((a) => !granted.has(a.id) && a.role !== 'admin')
  const choices = useMemo(() => branchChoices(group.branches), [group.branches])
  const branchName = useMemo(() => new Map(group.branches.map((b) => [b.id, b.name])), [group.branches])

  const chosenRole = mode === 'new' ? role : accounts.find((a) => a.id === Number(userId))?.role
  const canOperate = chosenRole === 'operator'

  const submit = async (e) => {
    e.preventDefault()
    setError('')
    if (mode === 'new' && !/^[A-Za-z0-9._@-]{2,100}$/.test(username.trim())) {
      setError('Enter a username of 2 to 100 letters, numbers, or . _ @ -')
      return
    }
    if (mode === 'existing' && !userId) {
      setError('Choose an account.')
      return
    }
    setSaving(true)
    try {
      const body = {
        ...(mode === 'new'
          ? { username: username.trim(), role }
          : { user_id: Number(userId), reset_password: reset }),
        access_level: canOperate ? level : 'view',
        branch_id: branch ? Number(branch) : null,
        expires_at: expires ? new Date(expires).toISOString() : null,
      }
      const res = await api.post(`/subnet-groups/${group.id}/users`, body)
      toast.success(
        `${res.data.username} can now access ${group.name}`,
        mode === 'new' ? 'They sign in with the group’s default password, then choose their own.' : undefined,
      )
      setUsername('')
      setUserId('')
      setReset(false)
      setBranch('')
      setExpires('')
      await onChanged()
    } catch (err) {
      setError(friendlyError(err, 'Access could not be granted.'))
    } finally {
      setSaving(false)
    }
  }

  const openEdit = (u) => {
    setEditError('')
    setEditLevel(u.access_level)
    setEditBranch(u.branch_id == null ? '' : String(u.branch_id))
    setEditExpires(toLocalInput(u.expires_at))
    setEditing(u)
  }

  const saveEdit = async (e) => {
    e.preventDefault()
    setEditSaving(true)
    setEditError('')
    try {
      await api.put(`/subnet-groups/${group.id}/users/${editing.id}`, {
        access_level: editing.role === 'operator' ? editLevel : 'view',
        branch_id: editBranch ? Number(editBranch) : null,
        expires_at: editExpires ? new Date(editExpires).toISOString() : null,
      })
      setEditing(null)
      toast.success('Access updated')
      await onChanged()
    } catch (err) {
      setEditError(friendlyError(err, 'Access could not be updated.'))
    } finally {
      setEditSaving(false)
    }
  }

  const revoke = async () => {
    try {
      await api.delete(`/subnet-groups/${group.id}/users/${revoking.id}`)
      setRevoking(null)
      await onChanged()
    } catch (err) {
      toast.error('Could not remove access', friendlyError(err))
    }
  }

  return (
    <div className="space-y-4">
      <form className="card-glass p-4 space-y-3" onSubmit={submit} noValidate>
        <div className="flex items-center justify-between gap-3 flex-wrap">
          <h3 className="ui-section-title" style={{ fontSize: 14 }}>Give an account access</h3>
          <Link
            to={`/accounts?group=${group.id}`}
            className="ui-meta inline-flex items-center gap-1"
            style={{ color: 'var(--accent-text)' }}
          >
            View in Accounts <ExternalLink size={12} aria-hidden="true" />
          </Link>
          <SegmentedControl
            ariaLabel="Account type"
            value={mode}
            onChange={(next) => { setMode(next); setError('') }}
            items={[
              { key: 'new', label: 'New account' },
              { key: 'existing', label: 'Existing account' },
            ]}
          />
        </div>

        {error && <Callout tone="danger" icon={ShieldCheck}>{error}</Callout>}

        {mode === 'new' ? (
          <div className="grid gap-3 sm:grid-cols-2">
            <TextField
              label="Username"
              required
              maxLength={100}
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoComplete="off"
              help="They sign in with the group's default password, then must choose their own."
            />
            <SelectField label="Role" value={role} onChange={(e) => setRole(e.target.value)}>
              <option value="auditor">Auditor</option>
              <option value="operator">Operator: can also open SSH</option>
            </SelectField>
          </div>
        ) : (
          <>
            <SelectField
              label="Account"
              required
              value={userId}
              onChange={(e) => setUserId(e.target.value)}
              help="This limits the account to its groups. It will no longer see other devices."
            >
              <option value="">Choose an account…</option>
              {grantable.map((a) => (
                <option key={a.id} value={a.id}>{a.username} ({ROLE_LABEL[a.role] || a.role})</option>
              ))}
            </SelectField>
            <Checkbox
              label="Reset this account's password to the group default"
              description="They must choose a new password at their next sign-in."
              checked={reset}
              onChange={(e) => setReset(e.target.checked)}
            />
          </>
        )}

        <AccessFields
          canOperate={canOperate}
          level={level}
          setLevel={setLevel}
          branch={branch}
          setBranch={setBranch}
          expires={expires}
          setExpires={setExpires}
          choices={choices}
          groupName={group.name}
        />

        <div className="flex justify-end">
          <Button type="submit" variant="primary" icon={UserPlus} loading={saving}>Give access</Button>
        </div>
      </form>

      <TableContainer className="subnet-table-fill">
        {group.users.length === 0 ? (
          <EmptyState
            icon={Users}
            title="No accounts have access"
            description="Administrators, and accounts that can see all devices, can still see this group."
          />
        ) : (
          <table className="ui-table">
            <thead>
              <tr>
                <th scope="col">Account</th>
                <th scope="col">Role</th>
                <th scope="col">Can</th>
                <th scope="col">Limited to</th>
                <th scope="col">Access ends</th>
                <th scope="col">Password</th>
                <th scope="col">Status</th>
                <th className="ui-cell-actions" scope="col"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {group.users.map((u) => (
                <tr key={u.id}>
                  <td className="ui-cell-primary">{u.username}</td>
                  <td><Tag>{ROLE_LABEL[u.role] || u.role}</Tag></td>
                  <td>{u.access_level === 'operate' ? 'View and change' : 'View only'}</td>
                  <td>{u.branch_id ? branchName.get(u.branch_id) : 'Whole group'}</td>
                  <td className="ui-num">{u.expires_at ? fmtDateTime(u.expires_at) : 'No end date'}</td>
                  <td>{u.must_change_password ? 'Must change' : 'Set by user'}</td>
                  <td>
                    {u.expired
                      ? <StatusBadge status="disabled" label="Expired" />
                      : <StatusBadge status={u.is_active ? 'active' : 'disabled'} label={u.is_active ? 'Active' : 'Disabled'} />}
                  </td>
                  <td className="ui-cell-actions">
                    <span className="inline-flex gap-1 justify-end">
                      <IconButton icon={Pencil} label={`Edit access for ${u.username}`} size="sm" onClick={() => openEdit(u)} />
                      <IconButton
                        icon={Trash2}
                        label={`Remove ${u.username} from this group`}
                        size="sm"
                        danger
                        onClick={() => setRevoking(u)}
                      />
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </TableContainer>

      {editing && (
        <Modal
          open
          onClose={() => setEditing(null)}
          closeOnOverlay={false}
          size="lg"
          title={`Access for ${editing.username}`}
          footer={(
            <>
              <Button variant="ghost" onClick={() => setEditing(null)}>Cancel</Button>
              <Button variant="primary" type="submit" form="edit-access-form" loading={editSaving}>Save access</Button>
            </>
          )}
        >
          <form id="edit-access-form" className="space-y-3" onSubmit={saveEdit} noValidate>
            {editError && <Callout tone="danger" icon={ShieldCheck}>{editError}</Callout>}
            <AccessFields
              canOperate={editing.role === 'operator'}
              level={editLevel}
              setLevel={setEditLevel}
              branch={editBranch}
              setBranch={setEditBranch}
              expires={editExpires}
              setExpires={setEditExpires}
              choices={choices}
              groupName={group.name}
            />
          </form>
        </Modal>
      )}

      <ConfirmDialog
        open={Boolean(revoking)}
        onClose={() => setRevoking(null)}
        onConfirm={revoke}
        title={`Remove ${revoking?.username}?`}
        message={`They lose access to the devices in ${group.name}. Their account stays, and an account with no groups left sees no devices.`}
        confirmLabel="Remove access"
      />
    </div>
  )
}

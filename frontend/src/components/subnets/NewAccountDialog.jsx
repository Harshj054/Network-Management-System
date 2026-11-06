import { useState } from 'react'
import { ShieldCheck, UserPlus } from 'lucide-react'
import api from '../../api'
import {
  Button, Callout, Modal, PasswordField, SelectField, TextField, friendlyError, useToast,
} from '../ui'

const USERNAME = /^[A-Za-z0-9._@-]{2,100}$/

/** Create an account with a temporary password it must replace at first login. */
export default function NewAccountDialog({ onClose, onCreated }) {
  const toast = useToast()
  const [username, setUsername] = useState('')
  const [role, setRole] = useState('auditor')
  const [scope, setScope] = useState('groups')
  const [password, setPassword] = useState('')
  const [errors, setErrors] = useState({})
  const [saveError, setSaveError] = useState('')
  const [saving, setSaving] = useState(false)

  const seesEverythingByRole = role === 'admin'

  const submit = async (e) => {
    e.preventDefault()
    const found = {}
    if (!USERNAME.test(username.trim())) found.username = 'Use 2 to 100 letters, numbers, or . _ @ -'
    if (password.length < 8) found.password = 'Use at least 8 characters.'
    else if (new TextEncoder().encode(password).length > 72) found.password = 'Use at most 72 characters.'
    setErrors(found)
    if (Object.keys(found).length) return

    setSaving(true)
    setSaveError('')
    try {
      const res = await api.post('/users', {
        username: username.trim(),
        role,
        device_scope: seesEverythingByRole ? 'all' : scope,
        password,
      })
      toast.success(`${res.data.username} created`, 'They must choose a new password at their first sign-in.')
      await onCreated(res.data)
    } catch (err) {
      setSaveError(friendlyError(err, 'The account could not be created.'))
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      closeOnOverlay={false}
      size="sm"
      icon={UserPlus}
      title="New account"
      footer={(
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" form="new-account-form" variant="primary" icon={UserPlus} loading={saving}>
            Create account
          </Button>
        </>
      )}
    >
      <form id="new-account-form" className="space-y-3" onSubmit={submit} noValidate>
        {saveError && <Callout tone="danger" icon={ShieldCheck}>{saveError}</Callout>}
        <TextField
          label="Username"
          required
          maxLength={100}
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          autoComplete="off"
          error={errors.username}
        />
        <SelectField label="Role" value={role} onChange={(e) => setRole(e.target.value)}>
          <option value="auditor">Auditor: views devices and audit records, scans and deletes devices, edits the topology</option>
          <option value="operator">Operator: can also change devices and open SSH</option>
          <option value="admin">Admin: full access</option>
        </SelectField>
        {seesEverythingByRole ? (
          <p className="ui-help m-0">An admin can see every device.</p>
        ) : (
          <SelectField
            label="Can see"
            value={scope}
            onChange={(e) => setScope(e.target.value)}
            help="An account limited to its groups sees nothing until you add it to a group. Only an auditor with all devices gets Compliance and Reports."
          >
            <option value="groups">Only the groups it is added to</option>
            <option value="all">All devices</option>
          </SelectField>
        )}
        <PasswordField
          label="Temporary password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete="new-password"
          help="Give this to them. They must replace it at their first sign-in."
          error={errors.password}
        />
      </form>
    </Modal>
  )
}

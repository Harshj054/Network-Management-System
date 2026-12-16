import { useState } from 'react'
import { Layers, ShieldCheck } from 'lucide-react'
import api from '../../api'
import { Button, Callout, Modal, PasswordField, TextField, friendlyError, useToast } from '../ui'
import EntriesEditor from './EntriesEditor'

/**
 * Create a group. Controls stay enabled and say what is missing when pressed,
 * because a form that silently refuses to act reads as a broken one.
 */
export default function NewGroupDialog({ onClose, onCreated, allowEmpty = false }) {
  const toast = useToast()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [entries, setEntries] = useState([])
  const [preview, setPreview] = useState(null)
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState('')
  const [errors, setErrors] = useState({})

  const validate = () => {
    const found = {}
    if (!name.trim()) found.name = 'Enter a group name.'
    if (!allowEmpty && !entries.some((e) => !e.exclude)) found.entries = 'Add at least one IP address, range, subnet or device.'
    else if (preview?.entries?.some((e) => e.error)) found.entries = 'Fix or remove the entries marked in red.'
    else if (preview?.conflicts?.length) found.entries = 'Resolve the overlaps with other groups first.'
    if (password.length < 8) found.password = 'Use at least 8 characters.'
    else if (new TextEncoder().encode(password).length > 72) found.password = 'Use at most 72 characters.'
    if (password !== confirm) found.confirm = 'These passwords do not match.'
    setErrors(found)
    return Object.keys(found).length === 0
  }

  const create = async (e) => {
    e.preventDefault()
    if (!validate()) return
    setSaving(true)
    setSaveError('')
    try {
      const res = await api.post('/subnet-groups', {
        name: name.trim(),
        description,
        default_password: password,
        entries: entries.map((x) => (x.device_id
          ? { device_id: x.device_id, exclude: Boolean(x.exclude) }
          : { value: x.value, exclude: Boolean(x.exclude) })),
      })
      toast.success('Group created', `${res.data.name} has ${res.data.device_count} device${res.data.device_count === 1 ? '' : 's'}.`)
      await onCreated(res.data)
    } catch (err) {
      setSaveError(friendlyError(err, 'The group could not be created.'))
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      closeOnOverlay={false}
      size="lg"
      icon={Layers}
      title="New group"
      description={allowEmpty
        ? 'Leave entries empty to create a group for a scan to fill, or add addresses now.'
        : 'Add a complete subnet, a range of IPs, single IPs or specific devices.'}
      footer={(
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" form="new-group-form" variant="primary" icon={Layers} loading={saving}>
            Create group
          </Button>
        </>
      )}
    >
      <div className="space-y-4">
        {saveError && <Callout tone="danger" icon={ShieldCheck}>{saveError}</Callout>}
        <TextField
          label="Group name"
          required
          maxLength={100}
          value={name}
          onChange={(e) => { setName(e.target.value); setErrors((x) => ({ ...x, name: undefined })) }}
          error={errors.name}
        />
        <TextField
          label="Description"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="Optional"
        />
        <EntriesEditor
          entries={entries}
          onChange={(next) => { setEntries(next); setErrors((x) => ({ ...x, entries: undefined })) }}
          onPreview={setPreview}
          error={errors.entries}
        />
        <form id="new-group-form" className="grid gap-3 sm:grid-cols-2" onSubmit={create} noValidate>
          <PasswordField
            label="Default password"
            required
            value={password}
            onChange={(e) => { setPassword(e.target.value); setErrors((x) => ({ ...x, password: undefined })) }}
            autoComplete="new-password"
            help="New accounts in this group sign in with this once, then must replace it."
            error={errors.password}
          />
          <PasswordField
            label="Confirm default password"
            required
            value={confirm}
            onChange={(e) => { setConfirm(e.target.value); setErrors((x) => ({ ...x, confirm: undefined })) }}
            autoComplete="new-password"
            error={errors.confirm}
          />
        </form>
      </div>
    </Modal>
  )
}

import { useState } from 'react'
import { Save, ShieldCheck, Trash2 } from 'lucide-react'
import api from '../../api'
import {
  Button, Callout, ConfirmDialog, PasswordField, TextField, friendlyError, useToast,
} from '../ui'
import EntriesEditor from './EntriesEditor'

export default function GroupSettingsTab({ group, onChanged, onDeleted }) {
  const toast = useToast()
  const [name, setName] = useState(group.name)
  const [description, setDescription] = useState(group.description || '')
  const [entries, setEntries] = useState(() => group.entries.map((e) => ({
    value: e.value, device_id: e.device_id, device_label: e.device_label, exclude: e.exclude,
  })))
  const [preview, setPreview] = useState(null)
  const [password, setPassword] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [confirmImpact, setConfirmImpact] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)

  const save = async () => {
    setConfirmImpact(false)
    setSaving(true)
    setError('')
    try {
      await api.put(`/subnet-groups/${group.id}`, {
        name,
        description,
        entries: entries.map((x) => (x.device_id
          ? { device_id: x.device_id, exclude: Boolean(x.exclude) }
          : { value: x.value, exclude: Boolean(x.exclude) })),
        ...(password ? { default_password: password } : {}),
      })
      setPassword('')
      toast.success('Group saved')
      await onChanged()
    } catch (err) {
      setError(friendlyError(err, 'The group could not be saved.'))
    } finally {
      setSaving(false)
    }
  }

  const submit = (e) => {
    e.preventDefault()
    setError('')
    if (!name.trim()) { setError('Enter a group name.'); return }
    if (!entries.some((x) => !x.exclude)) { setError('Add at least one IP address, range, subnet or device.'); return }
    if (preview?.entries?.some((x) => x.error)) { setError('Fix or remove the entries marked in red.'); return }
    if (preview?.conflicts?.length) { setError('Resolve the overlaps with other groups first.'); return }
    if (password && password.length < 8) { setError('Use at least 8 characters for the default password.'); return }
    if (preview?.leaving_count > 0) { setConfirmImpact(true); return }
    save()
  }

  const remove = async () => {
    try {
      await api.delete(`/subnet-groups/${group.id}`)
      toast.success(`${group.name} deleted`)
      await onDeleted()
    } catch (err) {
      setConfirmDelete(false)
      toast.error('Could not delete the group', friendlyError(err))
    }
  }

  const leaving = preview?.leaving_count || 0
  const affected = preview?.users_affected || 0

  return (
    <div className="space-y-4">
      <form className="card-glass p-4 space-y-3" onSubmit={submit} noValidate>
        {error && <Callout tone="danger" icon={ShieldCheck}>{error}</Callout>}
        <TextField
          label="Group name"
          required
          maxLength={100}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <TextField
          label="Description"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="Optional"
        />
        <EntriesEditor entries={entries} onChange={setEntries} groupId={group.id} onPreview={setPreview} />
        {leaving > 0 && (
          <Callout tone="warning" icon={ShieldCheck}>
            Saving removes {leaving} device{leaving === 1 ? '' : 's'} from this group
            {affected > 0 ? `, and ${affected} account${affected === 1 ? '' : 's'} may lose access to them.` : '.'}
          </Callout>
        )}
        <PasswordField
          label="New default password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          autoComplete="new-password"
          placeholder="Leave empty to keep the current one"
          help="Applies to accounts created from now on. Existing accounts keep their passwords."
        />
        <div className="flex justify-end">
          <Button type="submit" variant="primary" icon={Save} loading={saving}>Save changes</Button>
        </div>
      </form>

      <div className="card-glass p-4 flex items-center justify-between gap-4 flex-wrap">
        <div className="min-w-0">
          <h3 className="ui-section-title" style={{ fontSize: 13 }}>Delete this group</h3>
          <p className="ui-help m-0 mt-1">Its branches and access grants are removed. Devices and accounts stay.</p>
        </div>
        <Button variant="danger" icon={Trash2} onClick={() => setConfirmDelete(true)}>Delete group</Button>
      </div>

      <ConfirmDialog
        open={confirmImpact}
        onClose={() => setConfirmImpact(false)}
        onConfirm={save}
        title={`Remove ${leaving} device${leaving === 1 ? '' : 's'} from ${group.name}?`}
        message={`They also leave any branches in this group${affected > 0 ? `, and ${affected} account${affected === 1 ? '' : 's'} may lose access to them` : ''}.`}
        confirmLabel="Save changes"
      />
      <ConfirmDialog
        open={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        onConfirm={remove}
        title={`Delete ${group.name}?`}
        message={`Removes its ${group.branches.length} branches and ${group.users.length} access grants. Accounts limited to this group lose access to its devices.`}
        confirmLabel="Delete group"
      />
    </div>
  )
}

import { useEffect, useState } from 'react'
import api from '../../api'
import { Field } from '../ui'
import NewGroupDialog from './NewGroupDialog'

/** Group picker for a scan, with an inline "create new group" action. */
export default function GroupSelectWithCreate({
  value, onChange, disabled = false, allowCreate = false, className = '',
}) {
  const [groups, setGroups] = useState([])
  const [loading, setLoading] = useState(true)
  const [creating, setCreating] = useState(false)
  const [reloadKey, setReloadKey] = useState(0)

  useEffect(() => {
    let cancelled = false
    api.get('/subnet-groups')
      .then((r) => { if (!cancelled) setGroups(r.data) })
      .catch(() => { /* keep the list we already have */ })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [reloadKey])

  const choose = (next, group) => {
    onChange(next, group)
  }

  return (
    <>
      <Field
        label="Place results in group"
        htmlFor="scan-group"
        className={className}
        help="Every scanned IP, responding or not, joins this group."
      >
        <select
          id="scan-group"
          className="ui-select"
          value={value}
          disabled={disabled || loading}
          onChange={(e) => {
            if (e.target.value === '__create__') {
              setCreating(true)
              return
            }
            choose(e.target.value, groups.find((g) => `g:${g.id}` === e.target.value))
          }}
        >
          <option value="">No group</option>
          {groups.map((g) => (
            <option key={g.id} value={`g:${g.id}`}>{g.name}</option>
          ))}
          {allowCreate && <option value="__create__">+ Create new group…</option>}
        </select>
      </Field>
      {creating && (
        <NewGroupDialog
          allowEmpty
          onClose={() => setCreating(false)}
          onCreated={(group) => {
            setCreating(false)
            setReloadKey((k) => k + 1)
            choose(`g:${group.id}`, group)
          }}
        />
      )}
    </>
  )
}

import { useCallback, useEffect, useState } from 'react'
import { Network, Settings2, Users } from 'lucide-react'
import api from '../../api'
import { ErrorState, Tabs, friendlyError } from '../ui'
import { TableSkeleton } from '../ui'
import GroupDevicesTab from './GroupDevicesTab'
import GroupAccessTab from './GroupAccessTab'
import GroupSettingsTab from './GroupSettingsTab'
import { groupSummary } from './groupText'

/** One group: its devices and branches, who can access it, and its settings. */
export default function GroupPanel({ groupId, onChanged, onDeleted }) {
  const [group, setGroup] = useState(null)
  const [error, setError] = useState(null)
  const [tab, setTab] = useState('devices')

  const load = useCallback(async () => {
    try {
      const res = await api.get(`/subnet-groups/${groupId}`)
      setGroup(res.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'This group could not be loaded.'))
    }
  }, [groupId])

  // Fetch on mount. `load` sets state only after awaiting.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const reload = useCallback(async () => {
    await load()
    await onChanged()
  }, [load, onChanged])

  if (error) {
    return <ErrorState title="Unable to load this group" description={error} onRetry={load} />
  }
  if (!group) return <div className="card-glass"><TableSkeleton rows={8} columns={4} /></div>

  return (
    <div>
      <div className="mb-3">
        <h2 className="ui-section-title" style={{ fontSize: 15 }}>{group.name}</h2>
        <p className="ui-meta mt-0.5">
          <span className="ui-num">{groupSummary(group, 4)}</span>
          {group.description ? `. ${group.description}` : ''}
        </p>
      </div>

      <Tabs
        ariaLabel="Group sections"
        value={tab}
        onChange={setTab}
        className="mb-3"
        items={[
          { key: 'devices', label: 'Devices', icon: Network, count: group.device_count },
          { key: 'access', label: 'Access', icon: Users, count: group.users.length },
          { key: 'settings', label: 'Settings', icon: Settings2 },
        ]}
      />

      {tab === 'devices' && <GroupDevicesTab group={group} onChanged={reload} />}
      {tab === 'access' && <GroupAccessTab group={group} onChanged={reload} />}
      {tab === 'settings' && (
        <GroupSettingsTab group={group} onChanged={reload} onDeleted={onDeleted} />
      )}
    </div>
  )
}

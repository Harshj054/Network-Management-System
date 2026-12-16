import { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowLeft, Plus } from 'lucide-react'
import api from '../api'
import { Button, ErrorState, PageHeader, friendlyError } from '../components/ui'
import NewGroupDialog from '../components/subnets/NewGroupDialog'
import GroupPanel from '../components/subnets/GroupPanel'
import { groupSummary } from '../components/subnets/groupText'

/**
 * Groups: gather subnets, ranges, addresses and devices under one name, divide
 * them into branches, name devices, and decide who can reach them. For
 * administrators.
 */
export default function SubnetGroups() {
  const { groupId } = useParams()
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const [groups, setGroups] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [creating, setCreating] = useState(false)

  // A card opens its own page. The old ?group= link still resolves too.
  const selected = Number(groupId || searchParams.get('group')) || null
  const current = useMemo(
    () => groups.find((g) => g.id === selected) || null,
    [groups, selected],
  )

  const load = useCallback(async () => {
    try {
      const res = await api.get('/subnet-groups')
      setGroups(res.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'The groups could not be loaded.'))
    } finally {
      setLoading(false)
    }
  }, [])

  // Fetch on mount. `load` sets state only after awaiting.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const onCreated = async (group) => {
    setCreating(false)
    await load()
    navigate(`/groups/${group.id}`)
  }

  const onDeleted = async () => {
    await load()
    navigate('/groups')
  }

  return (
    <div className="anim-fade-up">
      <PageHeader
        title={selected ? (current?.name || 'Group') : 'Groups'}
        subtitle={selected && current
          ? `${groupSummary(current, 4)}${current.description ? `. ${current.description}` : ''}`
          : 'Organise devices by subnet, IP range or device, and control who can access each group'}
        actions={selected ? (
          <Button icon={ArrowLeft} onClick={() => navigate('/groups')}>All groups</Button>
        ) : undefined}
      />

      {error ? (
        <ErrorState title="Unable to load groups" description={error} onRetry={load} />
      ) : selected ? (
        <GroupPanel key={selected} groupId={selected} onChanged={load} onDeleted={onDeleted} />
      ) : (
        <nav className="subnet-list" aria-label="Groups">
          {loading && <p className="ui-meta px-2 py-3">Loading…</p>}
          {groups.map((g) => (
            <button
              key={g.id}
              type="button"
              className="subnet-list-item"
              onClick={() => navigate(`/groups/${g.id}`)}
            >
              <span className="subnet-list-name">{g.name}</span>
              <span className="subnet-card-counts">
                <span><strong>{g.device_count.toLocaleString()}</strong> device{g.device_count === 1 ? '' : 's'}</span>
                <span><strong>{g.branches.length.toLocaleString()}</strong> branch{g.branches.length === 1 ? '' : 'es'}</span>
                <span><strong>{g.user_count.toLocaleString()}</strong> account{g.user_count === 1 ? '' : 's'}</span>
              </span>
            </button>
          ))}
          <button
            type="button"
            className="subnet-list-item subnet-new-card"
            onClick={() => setCreating(true)}
          >
            <Plus size={22} aria-hidden="true" />
            <span className="subnet-list-name">New group</span>
            <span className="ui-meta">Create a group from addresses or devices.</span>
          </button>
        </nav>
      )}

      {creating && <NewGroupDialog onClose={() => setCreating(false)} onCreated={onCreated} />}
    </div>
  )
}

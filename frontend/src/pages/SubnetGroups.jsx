import { useCallback, useEffect, useState } from 'react'
import { FileUp, Layers, Network, Plus, Users } from 'lucide-react'
import api from '../api'
import { Button, EmptyState, ErrorState, PageHeader, Tabs, friendlyError } from '../components/ui'
import NewGroupDialog from '../components/subnets/NewGroupDialog'
import ImportGroupsDialog from '../components/subnets/ImportGroupsDialog'
import { groupSummary } from '../components/subnets/groupText'
import GroupPanel from '../components/subnets/GroupPanel'
import AccountsTab from '../components/subnets/AccountsTab'

/**
 * Groups: gather subnets, ranges, addresses and devices under one name, divide
 * them into branches, name devices, and decide who can reach them. For
 * administrators.
 */
export default function SubnetGroups() {
  const [tab, setTab] = useState('groups')
  const [groups, setGroups] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [selected, setSelected] = useState(null)
  const [creating, setCreating] = useState(false)
  const [importing, setImporting] = useState(false)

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

  // Fetch on mount. `load` sets state only after awaiting, so there is no
  // cascading render here; the rule cannot see past the call.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  const onCreated = async (group) => {
    setCreating(false)
    await load()
    setSelected(group.id)
  }

  const onDeleted = async () => {
    setSelected(null)
    await load()
  }

  return (
    <div className="anim-fade-up">
      <PageHeader
        title="Groups"
        subtitle="Organise devices by subnet, IP range or device, and control who can access each group"
        actions={tab === 'groups' && (
          <>
            <Button icon={FileUp} onClick={() => setImporting(true)}>Import CSV</Button>
            <Button variant="primary" icon={Plus} onClick={() => setCreating(true)}>New group</Button>
          </>
        )}
      />

      <Tabs
        ariaLabel="Group sections"
        value={tab}
        onChange={setTab}
        className="mb-4"
        items={[
          { key: 'groups', label: 'Groups', icon: Layers, count: groups.length },
          { key: 'accounts', label: 'Accounts', icon: Users },
        ]}
      />

      {tab === 'accounts' ? <AccountsTab /> : error ? (
        <ErrorState title="Unable to load groups" description={error} onRetry={load} />
      ) : !loading && groups.length === 0 ? (
        <div className="card-glass">
          <EmptyState
            icon={Layers}
            title="No groups yet"
            description="Create a group from a subnet, a range of IPs or specific devices, and control who can access it."
            action={<Button variant="primary" icon={Plus} onClick={() => setCreating(true)}>New group</Button>}
          />
        </div>
      ) : (
        <div className="subnet-layout">
          <nav className="subnet-list" aria-label="Groups">
            {loading && <p className="ui-meta px-2 py-3">Loading…</p>}
            {groups.map((g) => (
              <button
                key={g.id}
                type="button"
                className="subnet-list-item"
                aria-current={selected === g.id ? 'true' : undefined}
                onClick={() => setSelected(g.id)}
              >
                <span className="subnet-list-name">{g.name}</span>
                <span className="subnet-list-cidr ui-num truncate" title={groupSummary(g, 20)}>{groupSummary(g)}</span>
                <span className="ui-meta">
                  {g.device_count} device{g.device_count === 1 ? '' : 's'}
                  {g.branches.length > 0 && `, ${g.branches.length} branch${g.branches.length === 1 ? '' : 'es'}`}
                  {`, ${g.user_count} account${g.user_count === 1 ? '' : 's'}`}
                </span>
              </button>
            ))}
          </nav>

          <div className="subnet-main">
            {selected ? (
              <GroupPanel key={selected} groupId={selected} onChanged={load} onDeleted={onDeleted} />
            ) : !loading && (
              <div className="card-glass">
                <EmptyState
                  icon={Network}
                  title="Select a group"
                  description="Choose a group on the left to manage its devices, branches and access."
                />
              </div>
            )}
          </div>
        </div>
      )}

      {creating && <NewGroupDialog onClose={() => setCreating(false)} onCreated={onCreated} />}
      {importing && <ImportGroupsDialog onClose={() => setImporting(false)} onImported={load} />}
    </div>
  )
}

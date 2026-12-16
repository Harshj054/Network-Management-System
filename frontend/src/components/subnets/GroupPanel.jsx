import { useCallback, useEffect, useRef, useState } from 'react'
import { Activity, ChevronDown, Gauge, GitBranch, Network, Settings2, Timer, Users } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import api from '../../api'
import { ErrorState, TableSkeleton, friendlyError } from '../ui'
import GroupDevicesTab from './GroupDevicesTab'
import GroupAccessTab from './GroupAccessTab'
import GroupSettingsTab from './GroupSettingsTab'
import GroupPollingTab from './GroupPollingTab'
import GroupThresholdsTab from './GroupThresholdsTab'
import TrafficView from '../traffic/TrafficView'

/** One group: its devices and branches, who can access it, and its settings. */
export default function GroupPanel({ groupId, onChanged, onDeleted }) {
  const [group, setGroup] = useState(null)
  const [error, setError] = useState(null)
  const [searchParams] = useSearchParams()
  const [tab, setTab] = useState(() => {
    const t = searchParams.get('tab')
    if (['polling', 'thresholds', 'settings'].includes(t)) return 'settings'
    return ['devices', 'branches', 'access', 'traffic'].includes(t) ? t : 'devices'
  })
  const [menu, setMenu] = useState(null)
  const [deviceView, setDeviceView] = useState('all')
  const [branchView, setBranchView] = useState(null)
  const [createBranchSignal, setCreateBranchSignal] = useState(0)
  const tabsRef = useRef(null)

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

  useEffect(() => {
    const close = (event) => {
      if (!tabsRef.current?.contains(event.target)) setMenu(null)
    }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [])

  const reload = useCallback(async () => {
    await load()
    await onChanged()
  }, [load, onChanged])

  const clearBranchIntent = useCallback(() => setCreateBranchSignal(0), [])

  const toggleMenu = (name) => {
    setTab(name)
    setMenu((current) => (current === name ? null : name))
  }

  const chooseDeviceView = (value) => {
    setDeviceView(value)
    setTab('devices')
    setMenu(null)
  }

  const chooseBranch = (branch) => {
    if (branch === '__new__') {
      setCreateBranchSignal((n) => n + 1)
    } else {
      setBranchView(branch.id)
    }
    setTab('branches')
    setMenu(null)
  }

  // Old ?tab=polling / ?tab=thresholds links: open Settings at that section.
  const wantedSection = { polling: 'group-polling', thresholds: 'group-thresholds' }[searchParams.get('tab')]
  useEffect(() => {
    if (group && wantedSection) document.getElementById(wantedSection)?.scrollIntoView({ block: 'start' })
  }, [group, wantedSection])

  if (error) {
    return <ErrorState title="Unable to load this group" description={error} onRetry={load} />
  }
  if (!group) return <div className="card-glass"><TableSkeleton rows={8} columns={4} /></div>

  const selectedBranch = group.branches.find((b) => b.id === branchView) || group.branches[0] || null
  const activeBranchId = selectedBranch?.id ?? null

  return (
    <div>
      <div className="ui-tabs ui-tabs-with-menu" role="tablist" aria-label="Group sections" ref={tabsRef}>
        <div className="ui-tab-wrap">
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'devices'}
            className="ui-tab"
            onClick={() => { setTab('devices'); setMenu(null) }}
          >
            <Network size={14} aria-hidden="true" />
            Devices
            <span className="ui-segmented-count ui-num">{group.device_count}</span>
          </button>
          <button
            type="button"
            className="ui-tab-toggle"
            aria-label="Device options"
            aria-expanded={menu === 'devices'}
            onClick={() => toggleMenu('devices')}
          >
            <ChevronDown size={13} aria-hidden="true" />
          </button>
          {menu === 'devices' && (
            <div className="ui-tabs-menu" role="menu" aria-label="Device filter">
              <button type="button" role="menuitemradio" aria-checked={deviceView === 'all'} onClick={() => chooseDeviceView('all')}>
                All Devices
              </button>
              <button type="button" role="menuitemradio" aria-checked={deviceView === 'none'} onClick={() => chooseDeviceView('none')}>
                Not in Branch
              </button>
            </div>
          )}
        </div>

        <div className="ui-tab-wrap">
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'branches'}
            className="ui-tab"
            onClick={() => { setTab('branches'); setMenu(null) }}
          >
            <GitBranch size={14} aria-hidden="true" />
            Branches
            <span className="ui-segmented-count ui-num">{group.branches.length}</span>
          </button>
          <button
            type="button"
            className="ui-tab-toggle"
            aria-label="Branch options"
            aria-expanded={menu === 'branches'}
            onClick={() => toggleMenu('branches')}
          >
            <ChevronDown size={13} aria-hidden="true" />
          </button>
          {menu === 'branches' && (
            <div className="ui-tabs-menu" role="menu" aria-label="Branches">
              <button type="button" role="menuitem" onClick={() => chooseBranch('__new__')}>
                Add New Branch
              </button>
              {group.branches.map((b) => (
                <button
                  key={b.id}
                  type="button"
                  role="menuitemradio"
                  aria-checked={activeBranchId === b.id}
                  onClick={() => chooseBranch(b)}
                >
                  {b.name}
                </button>
              ))}
            </div>
          )}
        </div>

        <button
          type="button"
          role="tab"
          aria-selected={tab === 'access'}
          className="ui-tab"
          onClick={() => { setTab('access'); setMenu(null) }}
        >
          <Users size={14} aria-hidden="true" />
          Access
          <span className="ui-segmented-count ui-num">{group.users.length}</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'settings'}
          className="ui-tab"
          onClick={() => { setTab('settings'); setMenu(null) }}
        >
          <Settings2 size={14} aria-hidden="true" />
          Settings
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'traffic'}
          className="ui-tab"
          onClick={() => { setTab('traffic'); setMenu(null) }}
        >
          <Activity size={14} aria-hidden="true" />
          Traffic
        </button>
      </div>

      {tab === 'devices' && (
        <GroupDevicesTab
          group={group}
          onChanged={reload}
          section="devices"
          view={deviceView}
          onViewChange={setDeviceView}
        />
      )}
      {tab === 'branches' && (
        <GroupDevicesTab
          group={group}
          onChanged={reload}
          section="branches"
          view={activeBranchId || 'all'}
          onViewChange={setBranchView}
          createBranchSignal={createBranchSignal}
          onBranchIntentHandled={clearBranchIntent}
        />
      )}
      {tab === 'access' && <GroupAccessTab group={group} onChanged={reload} />}
      {tab === 'traffic' && <div className="mt-3"><TrafficView key={group.id} group={group} /></div>}
      {/* One Settings tab, three sections (formerly the Settings, Polling and
          Thresholds tabs). Old ?tab=polling / ?tab=thresholds links scroll to
          their section. */}
      {tab === 'settings' && (
        <div className="space-y-6">
          <section id="group-polling">
            <h3 className="ui-section-title mb-2 inline-flex items-center gap-2" style={{ fontSize: 14 }}>
              <Timer size={14} aria-hidden="true" /> Polling
            </h3>
            <GroupPollingTab group={group} />
          </section>
          <section id="group-thresholds">
            <h3 className="ui-section-title mb-2 inline-flex items-center gap-2" style={{ fontSize: 14 }}>
              <Gauge size={14} aria-hidden="true" /> Thresholds
            </h3>
            <GroupThresholdsTab key={group.id} group={group} />
          </section>
          <section id="group-general">
            <h3 className="ui-section-title mb-2 inline-flex items-center gap-2" style={{ fontSize: 14 }}>
              <Settings2 size={14} aria-hidden="true" /> General
            </h3>
            <GroupSettingsTab group={group} onChanged={reload} onDeleted={onDeleted} />
          </section>
        </div>
      )}
    </div>
  )
}

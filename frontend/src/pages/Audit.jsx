import { useState } from 'react'
import { Navigate, useSearchParams } from 'react-router-dom'
import { ShieldCheck, Server, ClipboardCheck } from 'lucide-react'
import { useAuth } from '../context/AuthContext'
import { PageHeader, Tabs } from '../components/ui'
import DevicesTab from '../components/audit/DevicesTab'
import ComplianceTab from '../components/audit/ComplianceTab'

/**
 * Audit and compliance.
 *
 * Two tabs (Reports moved to the Reports page). Originally three tabs by design rather than three pages: a reviewer moves between
 * "what is on this device", "does the estate match policy" and "give me the
 * document" constantly, and the report is drawn from the other two.
 * Splitting them across routes would make the common motion a navigation.
 *
 * Devices leads because it answers the first question asked of an NMS under
 * review: what do you actually manage. The activity trail is not browsable
 * here by choice -- it still records every change, feeds the Compliance and
 * Reports tabs, and is readable per device from a device's own record,
 * which is where "what happened to this box" is actually asked.
 *
 * Each tab states the difference between "nothing is wrong" and "nothing
 * has been checked" in its own empty state, because a reviewer has to be
 * able to tell those apart.
 */

const TABS = [
  { key: 'devices', label: 'Devices', icon: Server },
  { key: 'compliance', label: 'Compliance', icon: ClipboardCheck },
]


export default function Audit() {
  const { user } = useAuth()
  const [params] = useSearchParams()
  // Reports moved to the Reports page; old ?tab=reports links follow it.
  const [tab, setTab] = useState(() => (params.get('tab') === 'compliance' ? 'compliance' : 'devices'))
  const role = user?.role
  // Compliance and reports cover the whole estate, so an account limited to its
  // groups gets the device records only, limited to its own devices.
  const limited = Boolean(user?.restricted)

  if (params.get('tab') === 'reports') return <Navigate to="/reports?tab=reports" replace />
  return (
    <div className="anim-fade-up flex flex-col flex-1 min-h-0">
      <PageHeader
        title={limited ? 'Audit Panel' : 'Audit & compliance'}
        subtitle={limited
          ? 'What is on record for the devices you can access'
          : 'Every device on record and whether the estate matches policy. Reports are on the Reports page.'}
        leading={
          <span
            className="flex items-center justify-center shrink-0"
            style={{
              width: 34, height: 34, borderRadius: 'var(--r-md)',
              background: 'var(--accent-dim)', color: 'var(--accent)',
            }}
          >
            <ShieldCheck size={18} aria-hidden="true" />
          </span>
        }
      />

      {!limited && (
        <Tabs items={TABS} value={tab} onChange={setTab} ariaLabel="Audit sections" className="mb-4" />
      )}

      {tab === 'devices' && <DevicesTab role={limited ? undefined : role} />}

      {tab === 'compliance' && <ComplianceTab role={role} />}

    </div>
  )
}

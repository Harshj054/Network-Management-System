import { useState } from 'react'
import { Cable, Target } from 'lucide-react'
import { useAuth } from '../context/AuthContext'
import { useRealtime } from '../context/RealtimeContext'
import { PageHeader, Tabs } from '../components/ui'
import SlaTargets from '../components/sla/SlaTargets'
import LinkGroups from '../components/sla/LinkGroups'

/* Service levels (Tasks 3.2, 3.3, RFP #21–#23): availability and performance
   targets per scope, and primary/secondary link groups. */
export default function Sla() {
  const { user } = useAuth()
  const { slaVersion } = useRealtime() || {}
  const [tab, setTab] = useState('targets')
  const isAdmin = user?.role === 'admin' && !user?.restricted
  const canWriteLinks = ['admin', 'operator'].includes(user?.role)

  return (
    <div className="anim-fade-up">
      <PageHeader
        title="Service levels"
        subtitle="Availability and performance against target, with maintenance and unobserved time left out"
      />
      <Tabs ariaLabel="SLA views" value={tab} onChange={setTab} className="mb-4" items={[
        { key: 'targets', label: 'SLA targets', icon: Target },
        { key: 'links', label: 'Link groups', icon: Cable },
      ]} />
      {tab === 'targets' && <SlaTargets isAdmin={isAdmin} version={slaVersion} />}
      {tab === 'links' && <LinkGroups canWrite={canWriteLinks} version={slaVersion} />}
    </div>
  )
}

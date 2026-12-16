import { useEffect, useState } from 'react'
import { CalendarRange, FileText } from 'lucide-react'
import { Navigate, useSearchParams } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import { reportAccess } from '../utils/access'
import { PageHeader, Tabs } from '../components/ui'
import ReportsTab from '../components/audit/ReportsTab'
import ScheduledReports from './ReportSchedules'

/* Reports: on-demand documents (formerly Audit → Reports) and scheduled
   reports with their delivery targets (formerly the Report schedules page).
   Who sees what is unchanged: on-demand reports cover the whole estate, so an
   account limited to its groups does not get them; schedules are for admins
   (edit) and auditors (read). */
function reportTabs(user) {
  const can = reportAccess(user)
  return [
    can.reports && { key: 'reports', label: 'Reports', icon: FileText },
    can.schedules && { key: 'schedules', label: 'Schedules', icon: CalendarRange },
  ].filter(Boolean)
}

export default function Reports() {
  const { user } = useAuth()
  const [params] = useSearchParams()
  const tabs = reportTabs(user)
  const wanted = params.get('tab') === 'targets' ? 'schedules' : params.get('tab')
  const [tab, setTab] = useState(() => (tabs.some((t) => t.key === wanted) ? wanted : tabs[0]?.key))
  useEffect(() => {
    if (params.get('tab') === 'targets') window.location.hash = 'targets'
  }, [params])
  if (!tabs.length) return <Navigate to="/" replace />
  return (
    <div className="anim-fade-up">
      <PageHeader title="Reports"
        subtitle="Documents on demand, and the reports sent on a schedule with where they are delivered" />
      {tabs.length > 1 && <Tabs ariaLabel="Report views" value={tab} onChange={setTab} className="mb-4" items={tabs} />}
      {tab === 'reports' && <ReportsTab role={user?.role} />}
      {tab === 'schedules' && <ScheduledReports />}
    </div>
  )
}

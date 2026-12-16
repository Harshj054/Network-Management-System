import { Wrench } from 'lucide-react'
import { useMaintenance } from '../../context/MaintenanceContext'
import { fmtIst } from '../polling/polling'
import { MAINT_BG, MAINT_COLOR, componentsText } from './maintenance'

/* "Maintenance" pill for a device inside an active window (Task 3.1).
   Renders nothing when the device is not in maintenance. */
export default function MaintenanceBadge({ deviceId, compact = false }) {
  const { info } = useMaintenance()
  const occs = info(deviceId)
  if (!occs) return null
  const o = occs[0]
  const title = occs.map((x) => `${x.name} — until ${fmtIst(x.ends_at)} (${componentsText(x.components)})`).join('\n')
  return (
    <span className="ui-badge" style={{ background: MAINT_BG, color: MAINT_COLOR }} title={title}>
      <Wrench size={11} aria-hidden="true" />
      {compact ? 'Maint.' : 'Maintenance'}
      {!compact && occs.length === 1 && o.components ? ' (partial)' : ''}
    </span>
  )
}

import { StatusBadge } from '../ui'
import { LIFECYCLE_STATUS } from './lifecycle'

export default function LifecycleBadge({ status, size }) {
  const m = LIFECYCLE_STATUS[status] || LIFECYCLE_STATUS.unknown
  return <StatusBadge tone={m.tone} label={m.label} size={size} />
}

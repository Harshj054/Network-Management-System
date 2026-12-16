import { PageHeader } from '../components/ui'
import TrafficView from '../components/traffic/TrafficView'

/** Traffic per group, branch, location, device and interface (RFP #17). */
export default function Traffic() {
  return (
    <div className="space-y-4">
      <PageHeader
        title="Traffic"
        subtitle="Average, minimum, maximum and 95th-percentile throughput, summed per group, branch, location or device. Times are IST."
      />
      <TrafficView />
    </div>
  )
}

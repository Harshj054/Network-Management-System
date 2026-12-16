import PolicyDialog from './PolicyDialog'
import { COMPONENT_LABEL, usePollingMeta } from './polling'

/** "Apply polling…" for devices picked in the inventory. Mounted only while open. */
export default function BulkPollingDialog({ deviceIds, component, onClose, onSaved }) {
  const { limits, profiles } = usePollingMeta()
  return (
    <PolicyDialog
      open
      onClose={onClose}
      onSaved={onSaved}
      title={`${COMPONENT_LABEL[component]} · ${deviceIds.length} device${deviceIds.length === 1 ? '' : 's'}`}
      subject="Sets this on each device itself, overriding its group and branch. “Inherit” removes the device settings again."
      bulk={{ device_ids: deviceIds, component }}
      current={{ mode: 'interval', interval: 300 }}
      limits={limits}
      profiles={profiles}
    />
  )
}

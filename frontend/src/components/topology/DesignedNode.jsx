import { Handle, Position } from '@xyflow/react'
import { deviceTypeLabel } from './deviceTypes'
import DeviceIcon from './isoIcons'
import { useMaintenance } from '../../context/MaintenanceContext'

/**
 * A device as the user placed it.
 *
 * Drawn the way a network diagram draws one: an isometric picture of the
 * hardware carries the role (isoIcons.jsx), and the addressing sits
 * underneath as a label. Assigning a role therefore redraws the node rather
 * than only relabelling it.
 *
 * Reachability is the base the device stands on and the glow around it, set
 * from `data-status` in CSS. There is no status dot: a 12px dot in the corner
 * is sub-pixel at the zoom where a network fits on a screen, which is exactly
 * when an operator is scanning for the red one.
 *
 * Its own component rather than a variant of the discovered `DeviceNode` —
 * that one leads with vendor, because it renders what the fingerprinter found
 * rather than what a person decided.
 *
 * The handle set is deliberately identical to the discovered node's — same
 * ids, same sides — so the drag-to-connect gesture transfers between modes.
 */

// The on-canvas size the 64-unit viewBox is drawn at. The node sits in a
// 124x116 placement grid, so 84 leaves a gap on every side.
const DRAW = 84

export default function DesignedNode({ data, selected }) {
  const device = data.device
  const role = deviceTypeLabel(device.device_type)
  const { info } = useMaintenance()

  return (
    <div
      className={`tmap-node${selected ? ' sel' : ''}`}
      data-role={device.device_type || 'untagged'}
      data-status={info(device.id) ? 'maintenance' : (device.status || 'unknown')}
    >
      <div className="tmap-shape-wrap">
        <DeviceIcon type={device.device_type} size={DRAW} className="tmap-shape" />
      </div>

      <div className="tmap-node-label">
        <span className="tmap-node-ip">{device.ip_address}</span>
        <span className="tmap-node-host">{device.display_name || device.hostname || role || 'Untagged'}</span>
      </div>

      <Handle type="target" position={Position.Top} className="tmap-handle" />
      <Handle type="source" position={Position.Bottom} className="tmap-handle" />
      <Handle type="target" position={Position.Left} id="l" className="tmap-handle" />
      <Handle type="source" position={Position.Right} id="r" className="tmap-handle" />
    </div>
  )
}

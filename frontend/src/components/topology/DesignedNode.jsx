import { Handle, Position } from '@xyflow/react'
import { DEVICE_ICONS, deviceIconKey } from '../inventory/deviceIcon'
import { deviceTypeLabel } from './deviceTypes'
import { roleShape, SHAPE_BOX } from './nodeShapes'

/**
 * A device as the user placed it.
 *
 * Drawn the way a network diagram draws one: the silhouette carries the role
 * (circle = router, hexagon = firewall, flat box = switch), the glyph inside
 * disambiguates, and the addressing sits underneath as a label. Assigning a
 * role therefore reshapes the node rather than only relabelling it.
 *
 * Reachability is the fill, set from `data-status` in CSS. There is no status
 * dot: a 12px dot in the corner is sub-pixel at the zoom where a network fits
 * on a screen, which is exactly when an operator is scanning for the red one.
 *
 * Its own component rather than a variant of the discovered `DeviceNode` —
 * that one leads with vendor, because it renders what the fingerprinter found
 * rather than what a person decided.
 *
 * The handle set is deliberately identical to the discovered node's — same
 * ids, same sides — so the drag-to-connect gesture transfers between modes.
 */

// The glyph, and the on-canvas size the 64-unit viewBox is drawn at. The
// node sits in a 124x116 placement grid, so 84 leaves a gap on every side.
const ICON = 30
const DRAW = 84

export default function DesignedNode({ data, selected }) {
  const device = data.device
  const Icon = DEVICE_ICONS[deviceIconKey(device)]
  const shape = roleShape(device.device_type)
  const role = deviceTypeLabel(device.device_type)
  const [cx, cy] = shape.icon

  return (
    <div
      className={`tmap-node${selected ? ' sel' : ''}`}
      data-role={device.device_type || 'untagged'}
      data-status={device.status || 'unknown'}
    >
      <div className="tmap-shape-wrap">
        <svg
          className={`tmap-shape${shape.dashed ? ' dashed' : ''}`}
          viewBox={`0 0 ${SHAPE_BOX} ${SHAPE_BOX}`}
          width={DRAW}
          height={DRAW}
          aria-hidden="true"
        >
          {shape.path}
        </svg>

        {/* Glyph sits at the shape's visual centre, not the box's. */}
        <Icon
          className="tmap-shape-icon"
          size={ICON}
          aria-hidden="true"
          style={{
            left: `${(cx / SHAPE_BOX) * 100}%`,
            top: `${(cy / SHAPE_BOX) * 100}%`,
          }}
        />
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

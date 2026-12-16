import { Activity, ExternalLink, Radio, Route, Trash2, Unlink } from 'lucide-react'
import { Button, StatusBadge, Tag, Value } from '../ui'
import { DEVICE_TYPES, deviceTypeInfo } from './deviceTypes'

/**
 * Details and actions for whatever is selected on the designed canvas.
 *
 * Separate from the discovered view's `NodePanel` rather than a props-branch
 * on it: that panel is read-only, and teaching it about roles and removal
 * would mean editing the discovered code path.
 */
export default function DesignedPanel({
  node, edge, canEdit, onSetRole, onRemoveNode, onRemoveEdge, onOpenDevice, onDiagnose, roleSaving,
}) {
  if (edge) {
    return (
      <div className="tmap-panel">
        <p className="tmap-panel-title">Link</p>
        <p className="ui-help m-0 mb-2">Connects two placed devices.</p>
        {canEdit && (
          <Button size="sm" variant="danger" icon={Unlink} onClick={onRemoveEdge}>
            Remove link
          </Button>
        )}
      </div>
    )
  }

  if (!node) return null

  const d = node.data.device
  const current = deviceTypeInfo(d.device_type)

  return (
    <div className="tmap-panel">
      <div className="flex items-center gap-2 mb-1">
        <span className="tmap-panel-ip">{d.ip_address}</span>
        <StatusBadge status={d.status || 'unknown'} />
      </div>

      <p className="ui-meta m-0 mb-2 truncate" title={d.display_name || d.hostname || undefined}>
        <Value>{d.display_name || d.hostname}</Value>
      </p>

      <div className="tmap-panel-row">
        <span className="tmap-panel-key">Role</span>
        {current ? <Tag>{current.label}</Tag> : <span className="ui-meta">Untagged</span>}
      </div>

      {canEdit && (
        <>
          <select
            className="ui-select mt-1"
            value={d.device_type || ''}
            disabled={roleSaving}
            aria-label={`Role for ${d.ip_address}`}
            onChange={(e) => onSetRole(node, e.target.value || null)}
          >
            <option value="">Untagged</option>
            {DEVICE_TYPES.map((t) => (
              <option key={t.key} value={t.key}>{t.label}</option>
            ))}
          </select>
          <p className="ui-help mt-1 mb-0">
            Applies to the device everywhere — Inventory and device detail too,
            not just this diagram.
          </p>
        </>
      )}

      {/* Run from the NMS server; the output opens in a window. */}
      <div className="flex items-center gap-1.5 mt-3">
        <Button size="sm" variant="secondary" icon={Activity} onClick={() => onDiagnose(d, 'ping')}>
          Ping device
        </Button>
        <Button size="sm" variant="secondary" icon={Route} onClick={() => onDiagnose(d, 'traceroute')}>
          Trace route
        </Button>
        <Button size="sm" variant="secondary" icon={Radio} onClick={() => onDiagnose(d, 'monitor')}>
          Monitor
        </Button>
      </div>

      <div className="flex items-center gap-1.5 mt-1.5">
        <Button size="sm" variant="secondary" icon={ExternalLink} onClick={() => onOpenDevice(d.id)}>
          Open
        </Button>
        {canEdit && (
          <Button
            size="sm"
            variant="ghost"
            icon={Trash2}
            onClick={() => onRemoveNode(node)}
            title="Remove from this diagram. The device stays in inventory."
          >
            Remove
          </Button>
        )}
      </div>
    </div>
  )
}

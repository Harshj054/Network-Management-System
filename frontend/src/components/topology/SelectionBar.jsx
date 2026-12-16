import { useState } from 'react'
import { Cable, LayoutGrid, Trash2, X } from 'lucide-react'
import { Button } from '../ui'
import { DEVICE_TYPES } from './deviceTypes'

/**
 * Actions for several devices at once, shown while two or more are selected
 * on the network map (Ctrl/⌘-click, or Shift-drag a box).
 *
 *  Connect to…  then click the device they hang off: one request links them all
 *  Role         one role for all of them, e.g. every one is an access point
 *  Arrange      tidy them into a grid, beneath the device they connect to
 *  Remove       take them off this diagram (they stay in inventory)
 *
 * Moving needs no button: dragging any selected device moves the group.
 */
export default function SelectionBar({
  count, canEdit, canSetRole, busy, picking, arrangeOnConnect, onArrangeOnConnect,
  onStartConnect, onCancelConnect, onSetRole, onArrange, onRemove, onClear,
}) {
  const [role, setRole] = useState('')

  if (picking) {
    return (
      <div className="tsel-bar is-picking" role="status">
        <Cable size={15} aria-hidden="true" />
        <span className="tsel-text">
          Click the device to connect the <strong>{count}</strong> selected device{count === 1 ? '' : 's'} to
        </span>
        <label className="tsel-check">
          <input
            type="checkbox"
            checked={arrangeOnConnect}
            onChange={(e) => onArrangeOnConnect(e.target.checked)}
          />
          Arrange them beneath it
        </label>
        <Button size="sm" variant="ghost" onClick={onCancelConnect}>Cancel (Esc)</Button>
      </div>
    )
  }

  return (
    <div className="tsel-bar" role="toolbar" aria-label="Selected devices">
      <span className="tsel-count"><strong>{count}</strong> selected</span>
      {canEdit && (
        <>
          <span className="tsel-sep" aria-hidden="true" />
          <Button size="sm" variant="secondary" icon={Cable} onClick={onStartConnect} disabled={busy}>
            Connect to…
          </Button>
          {canSetRole && (
            <select
              className="ui-select tsel-role"
              value={role}
              disabled={busy}
              aria-label="Set the role of the selected devices"
              onChange={(e) => {
                const v = e.target.value
                setRole('')
                if (v) onSetRole(v === '__none' ? null : v)
              }}
            >
              <option value="">Set role…</option>
              {DEVICE_TYPES.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}
              <option value="__none">Untagged (clear role)</option>
            </select>
          )}
          <Button size="sm" variant="secondary" icon={LayoutGrid} onClick={onArrange} disabled={busy}>
            Arrange
          </Button>
          <Button size="sm" variant="ghost" icon={Trash2} onClick={onRemove} disabled={busy}
            title="Take them off this diagram. They stay in inventory.">
            Remove
          </Button>
        </>
      )}
      <span className="tsel-sep" aria-hidden="true" />
      <button type="button" className="tsel-close" onClick={onClear} aria-label="Clear selection" title="Clear selection (Esc)">
        <X size={14} />
      </button>
    </div>
  )
}

import { deviceName } from '../../utils/device'
import { useState, useEffect, useMemo } from 'react'
import { Modal, TextField, SelectField, Checkbox, Callout, Button, Field, SegmentedControl } from '../ui'
import api from '../../api'

/**
 * Place every inventory device in a subnet, optionally linked to a parent node.
 *
 * Only devices already in inventory are placed — there are no placeholder
 * nodes. That is a deliberate product decision, and when a CIDR matches
 * nothing the empty state says so explicitly and points at /discovery, because
 * otherwise "I know there are laptops on that subnet" reads as a bug.
 */

const CIDR_RE = /^\d{1,3}(\.\d{1,3}){3}\/\d{1,2}$/

// Above this many devices the drop needs a second, explicit confirmation;
// above HARD_CAP it is refused outright.
const CONFIRM_AT = 100
const HARD_CAP = 500

/* Discovery keeps every scanned address, so a range is often mostly addresses
   that never answered. Placing only the online ones is the default; "All"
   keeps the old behaviour. Online means the device's last poll found it up. */
const isOnline = (d) => d.status === 'up'

export default function SubnetDropModal({ open, onClose, nodes, placedDeviceIds, onPlace }) {
  const [cidr, setCidr] = useState('')
  const [parentId, setParentId] = useState('')
  const [linkToParent, setLinkToParent] = useState(true)
  const [which, setWhich] = useState('online') // 'online' | 'all'
  // `lookup` carries the CIDR it was fetched for, so a result that no longer
  // matches what is typed is simply not used — no clearing effect needed.
  const [lookup, setLookup] = useState(null)
  const [error, setError] = useState(null)
  const [acknowledged, setAcknowledged] = useState(false)
  const [placing, setPlacing] = useState(false)

  const trimmed = cidr.trim()
  const valid = CIDR_RE.test(trimmed)
  const matches = lookup && lookup.cidr === trimmed ? lookup.devices : null
  const loading = valid && !matches && !error

  // Debounced lookup. The server owns CIDR parsing; the regex above is only
  // for instant feedback while typing.
  useEffect(() => {
    if (!valid || matches) return undefined
    let cancelled = false
    const t = setTimeout(async () => {
      try {
        const res = await api.get('/devices', { params: { cidr: trimmed } })
        if (!cancelled) { setLookup({ cidr: trimmed, devices: res.data }); setError(null) }
      } catch (err) {
        if (!cancelled) setError(err.response?.data?.detail || 'Could not look up that subnet')
      }
    }, 400)
    return () => { cancelled = true; clearTimeout(t) }
  }, [trimmed, valid, matches])

  const { notPlaced, already, freshOnline } = useMemo(() => {
    if (!matches) return { notPlaced: [], already: [], freshOnline: [] }
    const notPlacedYet = matches.filter((d) => !placedDeviceIds.has(d.id))
    return {
      notPlaced: notPlacedYet,
      already: matches.filter((d) => placedDeviceIds.has(d.id)),
      freshOnline: notPlacedYet.filter(isOnline),
    }
  }, [matches, placedDeviceIds])
  const fresh = which === 'online' ? freshOnline : notPlaced
  const onlineTotal = matches ? matches.filter(isOnline).length : 0

  const tooMany = fresh.length > HARD_CAP
  const needsAck = fresh.length > CONFIRM_AT && !tooMany
  const canPlace = valid && fresh.length > 0 && !tooMany && (!needsAck || acknowledged)

  const submit = async () => {
    setPlacing(true)
    try {
      await onPlace(fresh, linkToParent && parentId ? Number(parentId) : null)
      onClose()
    } catch (err) {
      setError(err.response?.data?.detail || 'Could not place these devices')
    } finally {
      setPlacing(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Place a subnet"
      description="Adds the inventory devices in the range to the canvas."
      size="md"
      footer={(
        <>
          <Button variant="secondary" onClick={onClose} disabled={placing}>Cancel</Button>
          <Button onClick={submit} disabled={!canPlace} loading={placing}>
            {fresh.length > 0 ? `Place ${fresh.length} device${fresh.length === 1 ? '' : 's'}` : 'Place'}
          </Button>
        </>
      )}
    >
      <div className="flex flex-col gap-3">
        <TextField
          label="Subnet"
          required
          placeholder="10.200.10.0/24"
          value={cidr}
          onChange={(e) => { setCidr(e.target.value); setError(null) }}
          error={trimmed && !valid ? 'Enter a CIDR range, e.g. 10.200.10.0/24' : undefined}
          help={!trimmed ? 'IPv4 CIDR notation.' : undefined}
          autoFocus
        />

        <Field
          label="Devices to place"
          help={which === 'online'
            ? 'Only devices that answered their last poll. Offline and never-seen addresses are left out.'
            : 'Every inventory device in the range, whatever its status.'}
        >
          <SegmentedControl
            ariaLabel="Devices to place"
            value={which}
            onChange={(k) => { setWhich(k); setAcknowledged(false) }}
            items={[
              { key: 'online', label: 'Online only', ...(matches ? { count: freshOnline.length } : {}) },
              { key: 'all', label: 'All devices', ...(matches ? { count: notPlaced.length } : {}) },
            ]}
          />
        </Field>

        {nodes.length > 0 && (
          <>
            <SelectField
              label="Parent node"
              value={parentId}
              onChange={(e) => setParentId(e.target.value)}
              help="Devices are laid out in a grid beneath this node."
            >
              <option value="">No parent — place as a loose group</option>
              {nodes.map((n) => (
                <option key={n.id} value={n.id}>
                  {deviceName(n.device)}
                  {(n.device.display_name || n.device.hostname) ? ` — ${n.device.ip_address}` : ''}
                </option>
              ))}
            </SelectField>

            {parentId && (
              <Checkbox
                label="Link each device to the parent"
                checked={linkToParent}
                onChange={(e) => setLinkToParent(e.target.checked)}
              />
            )}
          </>
        )}

        {error && <Callout tone="danger">{error}</Callout>}

        {loading && <p className="ui-help m-0">Looking up {trimmed}…</p>}

        {matches && !loading && matches.length === 0 && (
          <Callout tone="warning">
            No inventory devices fall in {trimmed}. Only devices already in
            inventory can be placed — the canvas does not create placeholders.
            Scan the range from Discovery first, then come back.
          </Callout>
        )}

        {matches && !loading && matches.length > 0 && (
          <p className="ui-help m-0">
            Matched <strong>{matches.length}</strong> ({onlineTotal} online)
            {already.length > 0 && <> · {already.length} already on the canvas</>}
            {' · '}<strong>{fresh.length}</strong> will be placed.
          </p>
        )}

        {which === 'online' && matches && !loading && notPlaced.length > 0 && freshOnline.length === 0 && (
          <Callout tone="warning">
            None of the {notPlaced.length} device{notPlaced.length === 1 ? '' : 's'} not yet on the
            canvas is online. Choose All devices to place them anyway.
          </Callout>
        )}

        {tooMany && (
          <Callout tone="danger">
            {fresh.length} devices is more than one canvas can usefully show.
            Narrow the prefix — a /24 at a time keeps the diagram readable.
          </Callout>
        )}

        {needsAck && (
          <Callout tone="warning">
            <Checkbox
              label={`Yes, place all ${fresh.length} devices`}
              checked={acknowledged}
              onChange={(e) => setAcknowledged(e.target.checked)}
            />
          </Callout>
        )}
      </div>
    </Modal>
  )
}

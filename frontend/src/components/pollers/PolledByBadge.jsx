import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import api from '../../api'
import { Tag, Tooltip } from '../ui'

/**
 * Which poller watches this device (Task 10.1), and whether it sits behind
 * a data diode (Task 10.2). Silent when the placement cannot be read, e.g.
 * for an account without access to the Pollers API.
 */
export default function PolledByBadge({ deviceId, zone }) {
  const [p, setP] = useState(null)
  useEffect(() => {
    let live = true
    api.get(`/pollers/device/${deviceId}`)
      .then((r) => { if (live) setP(r.data) })
      .catch(() => { if (live) setP(null) })
    return () => { live = false }
  }, [deviceId])

  const ot = zone === 'ot' || p?.reason === 'ot-unassigned'
  if (!p) return ot ? <Tag tone="warning">OT · one-way</Tag> : null

  let tone = 'neutral'
  let text = `Polled by ${p.effective || 'central'}`
  if (!p.polled) {
    tone = 'danger'
    text = p.reason === 'ot-unassigned' ? 'Not polled (no OT edge)' : `Not polled (${p.owner} offline)`
  } else if (p.failed_over) {
    tone = 'warning'
    text = `Failed over to ${p.effective || 'central'}`
  } else if (p.effective && p.effective !== 'central') {
    tone = 'accent'
  }
  const chain = (p.chain || []).join(' → ')
  return (
    <>
      <Tooltip content={chain ? `Owner ${p.owner || '—'} · path ${chain}` : `Owner ${p.owner || 'central'}`}>
        <Link to="/polling?tab=placement"><Tag tone={tone}>{text}</Tag></Link>
      </Tooltip>
      {ot && <Tag tone="warning">OT · one-way</Tag>}
    </>
  )
}

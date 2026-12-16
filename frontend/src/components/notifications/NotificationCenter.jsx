import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { BellRing, Check, CheckCheck, VolumeX } from 'lucide-react'
import api from '../../api'
import { useRealtime } from '../../context/RealtimeContext'
import { Button, Modal, SeverityBadge } from '../ui'
import { PREFS_CHANGED, playSound, unlockAudio, audioReady } from './sounds'
import { fmtIst } from '../polling/polling'

/**
 * Pop-up and audio notifications for the signed-in person (Task 5.1).
 *
 * The inbox is read on load and whenever the live feed says something new
 * arrived for this user. Pop-ups stay on screen until acknowledged — there
 * is no way to dismiss them otherwise. Audio items play once, with this
 * person's own volume, and are then acknowledged quietly. Browsers block
 * sound until the page has been clicked; until then a small hint offers to
 * enable it.
 */
export default function NotificationCenter() {
  const { notificationVersion } = useRealtime() || {}
  const [items, setItems] = useState([])
  const [prefs, setPrefs] = useState(null)
  const [blocked, setBlocked] = useState(false)
  const [busy, setBusy] = useState(false)
  const played = useRef(new Set())

  const load = useCallback(() => {
    api.get('/notifications/inbox').then((r) => setItems(r.data || [])).catch(() => {})
  }, [])

  useEffect(() => { load() }, [load, notificationVersion])

  useEffect(() => {
    const read = () => api.get('/notifications/preferences').then((r) => setPrefs(r.data)).catch(() => {})
    read()
    window.addEventListener(PREFS_CHANGED, read)
    return () => window.removeEventListener(PREFS_CHANGED, read)
  }, [])

  const playPending = useCallback(() => {
    const audio = items.filter((i) => i.kind === 'audio' && !played.current.has(i.id))
    if (!audio.length) { setBlocked(false); return }
    if (!audioReady()) { setBlocked(true); return }
    setBlocked(false)
    // One sound per batch (the most severe), so a burst does not become noise.
    const rank = { critical: 4, major: 3, minor: 2, warning: 1 }
    const top = [...audio].sort((a, b) => (rank[b.severity] || 0) - (rank[a.severity] || 0))[0]
    const vol = prefs?.audio?.[top.severity]?.volume ?? 0.7
    if (!prefs?.muted) playSound(top.sound || 'beep', vol)
    const ids = audio.map((i) => i.id)
    ids.forEach((id) => played.current.add(id))
    api.post('/notifications/inbox/ack', { ids }).catch(() => {})
    setItems((xs) => xs.filter((x) => !ids.includes(x.id)))
  }, [items, prefs])

  // Deferred a tick: this reacts to the inbox arriving, which is an external event.
  useEffect(() => {
    const t = setTimeout(playPending, 0)
    return () => clearTimeout(t)
  }, [playPending])

  // The first click anywhere unlocks audio, then anything waiting plays.
  useEffect(() => {
    if (!blocked) return undefined
    const onGesture = () => { unlockAudio().then((ok) => { if (ok) playPending() }) }
    window.addEventListener('pointerdown', onGesture, { once: true })
    window.addEventListener('keydown', onGesture, { once: true })
    return () => {
      window.removeEventListener('pointerdown', onGesture)
      window.removeEventListener('keydown', onGesture)
    }
  }, [blocked, playPending])

  const popups = items.filter((i) => i.kind === 'popup')

  const ack = async (ids) => {
    setBusy(true)
    try {
      await api.post('/notifications/inbox/ack', ids ? { ids } : {})
      setItems((xs) => (ids ? xs.filter((x) => !ids.includes(x.id)) : xs.filter((x) => x.kind !== 'popup')))
    } catch { /* stays open; the next load shows the truth */ } finally { setBusy(false) }
  }

  return (
    <>
      {blocked && (
        <button
          type="button"
          onClick={() => unlockAudio().then((ok) => ok && playPending())}
          className="ui-btn ui-btn-secondary"
          style={{ position: 'fixed', right: 20, bottom: 20, zIndex: 60, boxShadow: 'var(--elev-3)' }}
        >
          <VolumeX size={15} aria-hidden="true" /> Sound blocked — click to enable alert sounds
        </button>
      )}
      {popups.length > 0 && (
        <Modal
          open
          onClose={() => { /* acknowledgement is the only way out */ }}
          closeOnOverlay={false}
          size="lg"
          icon={BellRing}
          iconTone="danger"
          title={popups.length === 1 ? 'Alarm notification' : `${popups.length} alarm notifications`}
          description="Stays on screen until you acknowledge it."
          footer={(
            <>
              <Link to="/alerts" className="ui-btn ui-btn-ghost mr-auto">Open alerts</Link>
              {popups.length > 1 && (
                <Button variant="primary" icon={CheckCheck} loading={busy} onClick={() => ack(null)}>Acknowledge all</Button>
              )}
            </>
          )}
        >
          <ul className="space-y-2" style={{ maxHeight: '55vh', overflowY: 'auto', listStyle: 'none', padding: 0, margin: 0 }}>
            {popups.map((p) => (
              <li key={p.id} className="flex items-start gap-3 p-3"
                  style={{ border: '1px solid var(--border-subtle)', borderRadius: 8, background: 'var(--bg-hover)' }}>
                <SeverityBadge severity={p.severity} />
                <div className="flex-1 min-w-0">
                  <div className="font-medium text-[13px]" style={{ color: 'var(--text-primary)' }}>{p.title}</div>
                  {p.message && p.message !== p.title && (
                    <div className="text-[12.5px] break-words" style={{ color: 'var(--text-secondary)' }}>{p.message}</div>
                  )}
                  <div className="ui-meta mt-1">
                    {fmtIst(p.created_at)}
                    {p.alert_id ? <> · <Link to="/alerts">alarm #{p.alert_id}</Link></> : null}
                  </div>
                </div>
                <Button size="sm" variant="primary" icon={Check} disabled={busy} onClick={() => ack([p.id])}>Acknowledge</Button>
              </li>
            ))}
          </ul>
        </Modal>
      )}
    </>
  )
}

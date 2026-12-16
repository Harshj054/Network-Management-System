import { useEffect, useState } from 'react'
import { Play, Save } from 'lucide-react'
import api from '../../api'
import { PREFS_CHANGED, SOUNDS, playSound, unlockAudio } from './sounds'
import {
  Button, ErrorState, Modal, SeverityBadge, Switch, TableContainer, TableSkeleton, TableToolbar,
  friendlyError, useToast,
} from '../ui'
import { SEVERITIES } from '../rules/constants'

/* Each account's own alert sounds. Personal, so it lives in the account menu
   (sidebar footer) rather than among the administrators' notification tabs. */
export function AlertSoundPrefs() {
  const toast = useToast()
  const [prefs, setPrefs] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    api.get('/notifications/preferences').then((r) => setPrefs(r.data)).catch((e) => setError(friendlyError(e)))
  }, [])
  if (error) return <ErrorState description={error} />
  if (!prefs) return <TableSkeleton rows={4} columns={4} />
  const setSev = (sev, k, v) => setPrefs((p) => ({ ...p, audio: { ...p.audio, [sev]: { ...p.audio[sev], [k]: v } } }))
  const preview = async (sev) => {
    await unlockAudio()
    if (!playSound(prefs.audio[sev].sound, prefs.audio[sev].volume)) toast.error('Sound is blocked', 'Your browser did not allow audio.')
  }
  const save = async () => {
    setBusy(true)
    try {
      const r = await api.put('/notifications/preferences', prefs)
      setPrefs(r.data); window.dispatchEvent(new Event(PREFS_CHANGED)); toast.success('Alert sounds saved')
    } catch (err) { toast.error('Unable to save', friendlyError(err)) } finally { setBusy(false) }
  }
  return (
    <>
      <TableToolbar>
        <Switch checked={prefs.muted} onChange={(v) => setPrefs((p) => ({ ...p, muted: v }))} label="Mute all alert sounds" />
        <Button className="ml-auto" variant="primary" icon={Save} loading={busy} onClick={save}>Save</Button>
      </TableToolbar>
      <TableContainer attached>
        <table className="ui-table">
          <thead><tr><th>Severity</th><th>Play a sound</th><th>Sound</th><th>Volume</th><th /></tr></thead>
          <tbody>
            {SEVERITIES.map((sev) => {
              const a = prefs.audio[sev]
              return (
                <tr key={sev} style={{ opacity: prefs.muted ? 0.6 : 1 }}>
                  <td><SeverityBadge severity={sev} /></td>
                  <td><Switch checked={a.enabled} onChange={(v) => setSev(sev, 'enabled', v)} label={a.enabled ? 'On' : 'Off'} /></td>
                  <td>
                    <select className="ui-select" style={{ width: 130 }} value={a.sound} aria-label={`${sev} sound`}
                            onChange={(e) => setSev(sev, 'sound', e.target.value)}>
                      {SOUNDS.map((s) => <option key={s} value={s}>{s}</option>)}
                    </select>
                  </td>
                  <td>
                    <input type="range" min={0} max={1} step={0.05} value={a.volume} aria-label={`${sev} volume`}
                           onChange={(e) => setSev(sev, 'volume', Number(e.target.value))} />
                    <span className="ui-meta ml-2 ui-num">{Math.round(a.volume * 100)}%</span>
                  </td>
                  <td><Button size="sm" variant="ghost" icon={Play} onClick={() => preview(sev)}>Preview</Button></td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </TableContainer>
      <p className="ui-help mt-2">These apply when an audio channel notifies you. Pop-ups stay on screen until you acknowledge them.</p>
    </>
  )
}

export default function AlertSoundsModal({ open, onClose }) {
  return (
    <Modal open={open} onClose={onClose} title="My alert sounds" size="lg">
      {open && <AlertSoundPrefs />}
    </Modal>
  )
}

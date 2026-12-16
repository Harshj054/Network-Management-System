/**
 * Alert sounds generated with WebAudio (Task 5.1): no audio files to ship,
 * and each is distinct enough to tell severities apart by ear.
 */
export const SOUNDS = ['siren', 'alarm', 'beep', 'chime', 'bell']
/** Window event the preferences page fires so the notification center re-reads them. */
export const PREFS_CHANGED = 'nms-notification-prefs-changed'

let ctx = null

export function audioContext() {
  if (!ctx) {
    const AC = window.AudioContext || window.webkitAudioContext
    if (!AC) return null
    ctx = new AC()
  }
  return ctx
}

/** True when the browser will play sound now (it needs a user gesture first). */
export function audioReady() {
  const c = audioContext()
  return Boolean(c) && c.state === 'running'
}

export async function unlockAudio() {
  const c = audioContext()
  if (c && c.state !== 'running') {
    try { await c.resume() } catch { /* still blocked */ }
  }
  return audioReady()
}

function tone(c, { at, dur, freq, to, type = 'sine', vol }) {
  const osc = c.createOscillator()
  const gain = c.createGain()
  osc.type = type
  osc.frequency.setValueAtTime(freq, at)
  if (to) osc.frequency.linearRampToValueAtTime(to, at + dur)
  gain.gain.setValueAtTime(0.0001, at)
  gain.gain.exponentialRampToValueAtTime(Math.max(0.0002, vol), at + 0.02)
  gain.gain.exponentialRampToValueAtTime(0.0001, at + dur)
  osc.connect(gain).connect(c.destination)
  osc.start(at)
  osc.stop(at + dur + 0.05)
}

/** Play one of SOUNDS at volume 0..1. Returns false if audio is blocked. */
export function playSound(name, volume = 0.7) {
  const c = audioContext()
  if (!c || c.state !== 'running') return false
  const v = Math.max(0, Math.min(1, volume)) * 0.4
  const t = c.currentTime + 0.02
  switch (name) {
    case 'siren':
      for (let i = 0; i < 3; i++) tone(c, { at: t + i * 0.6, dur: 0.6, freq: 600, to: 1200, type: 'sawtooth', vol: v * 0.6 })
      break
    case 'alarm':
      for (let i = 0; i < 6; i++) tone(c, { at: t + i * 0.2, dur: 0.12, freq: i % 2 ? 880 : 660, type: 'square', vol: v * 0.5 })
      break
    case 'chime':
      [523.25, 659.25, 783.99].forEach((f, i) => tone(c, { at: t + i * 0.18, dur: 0.6, freq: f, vol: v }))
      break
    case 'bell':
      tone(c, { at: t, dur: 1.4, freq: 880, vol: v })
      tone(c, { at: t, dur: 1.2, freq: 1760, vol: v * 0.3 })
      break
    case 'beep':
    default:
      tone(c, { at: t, dur: 0.15, freq: 1000, type: 'square', vol: v * 0.5 })
      tone(c, { at: t + 0.25, dur: 0.15, freq: 1000, type: 'square', vol: v * 0.5 })
  }
  return true
}

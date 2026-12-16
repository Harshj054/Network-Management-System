import { useEffect, useState } from 'react'
import { Loader2, Radar } from 'lucide-react'
import api from '../../api'
import { Modal } from '../ui'
import { fmtTime, protocolMeta } from './linkLegend'

/** Discovery schedule and map display settings (Tasks 6.2 / 7.2).
 *  Everyone may look; only administrators change them. */
export default function TopologySettings({ open, onClose, isAdmin, canRun, onRan }) {
  const [s, setS] = useState(null)
  const [form, setForm] = useState(null)
  const [saving, setSaving] = useState(false)
  const [running, setRunning] = useState(false)
  const [msg, setMsg] = useState(null)

  useEffect(() => {
    if (!open) return
    let live = true
    api.get('/topology/settings').then((r) => {
      if (!live) return
      setS(r.data)
      setForm({
        enabled: r.data.enabled, interval_minutes: r.data.interval_minutes,
        age_out_hours: r.data.age_out_hours, min_confidence: r.data.min_confidence,
        geo_tile_mode: r.data.geo_tile_mode, geo_tile_url: r.data.geo_tile_url || '',
        geo_attribution: r.data.geo_attribution || '',
      })
    }).catch((e) => live && setMsg({ error: e.response?.data?.detail || 'Could not load settings' }))
    return () => { live = false }
  }, [open])

  const set = (k) => (e) => {
    const v = e.target.type === 'checkbox' ? e.target.checked
      : e.target.type === 'number' ? Number(e.target.value) : e.target.value
    setForm((f) => ({ ...f, [k]: v }))
  }

  const save = async () => {
    setSaving(true); setMsg(null)
    try {
      const body = { ...form, geo_tile_url: form.geo_tile_url || null, geo_attribution: form.geo_attribution || null }
      const r = await api.put('/topology/settings', body)
      setS(r.data); setMsg({ ok: 'Saved' })
    } catch (e) {
      const d = e.response?.data?.detail
      setMsg({ error: Array.isArray(d) ? d.map((x) => x.msg).join('; ') : d || 'Save failed' })
    } finally { setSaving(false) }
  }

  const runNow = async () => {
    setRunning(true); setMsg(null)
    try {
      const r = await api.post('/topology/discover')
      setS((cur) => ({ ...cur, last_result: r.data, last_run_at: new Date().toISOString() }))
      setMsg({ ok: `Found ${r.data.links ?? r.data.discovered ?? 0} links` })
      onRan?.()
    } catch (e) {
      setMsg({ error: e.response?.data?.detail || 'Discovery failed' })
    } finally { setRunning(false) }
  }

  const res = s?.last_result || {}
  const dis = !isAdmin

  return (
    <Modal open={open} onClose={onClose} title="Topology discovery" size="lg"
      description="LLDP, CDP, FDP, SONMP, MAC forwarding tables, ARP and routes, walked on a schedule."
      footer={
        <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', width: '100%' }}>
          {canRun && (
            <button className="ui-btn ui-btn-sm" onClick={runNow} disabled={running}>
              {running ? <Loader2 size={13} className="animate-spin" /> : <Radar size={13} />} Run now
            </button>
          )}
          <button className="ui-btn ui-btn-sm" onClick={onClose}>Close</button>
          {isAdmin && (
            <button className="ui-btn ui-btn-sm ui-btn-primary" onClick={save} disabled={saving || !form}>
              {saving ? 'Saving…' : 'Save'}
            </button>
          )}
        </div>
      }>
      {!form ? (msg?.error ? <p style={{ color: 'var(--danger)' }}>{msg.error}</p> : <p>Loading…</p>) : (
        <div style={{ display: 'grid', gap: 16 }}>
          {!isAdmin && <p style={{ fontSize: 12, color: 'var(--text-muted)', margin: 0 }}>Only administrators can change these settings.</p>}
          <fieldset style={{ border: '1px solid var(--border)', borderRadius: 8, padding: 12 }}>
            <legend style={{ fontSize: 12, fontWeight: 600, padding: '0 4px' }}>Schedule</legend>
            <label style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 13 }}>
              <input type="checkbox" checked={form.enabled} onChange={set('enabled')} disabled={dis} />
              Run topology discovery automatically
            </label>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 10, marginTop: 10 }}>
              <label className="ui-label">Every (minutes)
                <input className="ui-input" type="number" min="5" max="10080" value={form.interval_minutes} onChange={set('interval_minutes')} disabled={dis} />
              </label>
              <label className="ui-label">Remove links not seen for (hours)
                <input className="ui-input" type="number" min="1" max="8760" value={form.age_out_hours} onChange={set('age_out_hours')} disabled={dis} />
              </label>
              <label className="ui-label">Default minimum confidence (%)
                <input className="ui-input" type="number" min="0" max="100" value={form.min_confidence} onChange={set('min_confidence')} disabled={dis} />
              </label>
            </div>
            <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 10 }}>
              Last run: {fmtTime(s.last_run_at)}
              {s.enabled && <> · Next run: {s.next_run_at ? fmtTime(s.next_run_at) : 'within a minute'}</>}
              {!s.enabled && ' · Schedule off'}
            </div>
            {res.status && (
              <div style={{ fontSize: 12, marginTop: 8, display: 'flex', flexWrap: 'wrap', gap: 10 }}>
                <span>{res.devices_scanned ?? 0} devices walked</span>
                <span>{res.links ?? 0} links ({res.created ?? 0} new, {res.aged_out ?? 0} aged out)</span>
                <span>{res.subnets ?? 0} subnets</span>
                <span>{res.fdb_entries ?? 0} MAC entries</span>
                {res.seconds != null && <span>{res.seconds}s</span>}
                {Object.entries(res.by_protocol || {}).map(([p, n]) => (
                  <span key={p} style={{ color: protocolMeta(p).color }}>{protocolMeta(p).label}: {n}</span>
                ))}
              </div>
            )}
          </fieldset>
          <fieldset style={{ border: '1px solid var(--border)', borderRadius: 8, padding: 12 }}>
            <legend style={{ fontSize: 12, fontWeight: 600, padding: '0 4px' }}>Geo map tiles</legend>
            <div style={{ display: 'grid', gridTemplateColumns: '160px 1fr', gap: 10 }}>
              <label className="ui-label">Background
                <select className="ui-select" value={form.geo_tile_mode} onChange={set('geo_tile_mode')} disabled={dis}>
                  <option value="none">None (offline grid)</option>
                  <option value="local">Local tile folder</option>
                  <option value="url">Tile server URL</option>
                </select>
              </label>
              {form.geo_tile_mode === 'url' ? (
                <label className="ui-label">Tile URL template
                  <input className="ui-input" placeholder="https://tiles.example.org/{z}/{x}/{y}.png"
                    value={form.geo_tile_url} onChange={set('geo_tile_url')} disabled={dis} />
                </label>
              ) : (
                <p style={{ fontSize: 12, color: 'var(--text-muted)', margin: '18px 0 0' }}>
                  {form.geo_tile_mode === 'local'
                    ? 'Served from backend/storage/tiles/{z}/{x}/{y}.png. Copy pre-downloaded tiles there.'
                    : 'Draws a latitude/longitude grid; needs no network access.'}
                </p>
              )}
            </div>
            <label className="ui-label" style={{ marginTop: 10, display: 'block' }}>Attribution
              <input className="ui-input" value={form.geo_attribution} onChange={set('geo_attribution')} disabled={dis}
                placeholder="© map data contributors" />
            </label>
          </fieldset>
          {msg?.error && <p style={{ color: 'var(--danger)', margin: 0 }}>{msg.error}</p>}
          {msg?.ok && <p style={{ color: 'var(--success)', margin: 0 }}>{msg.ok}</p>}
        </div>
      )}
    </Modal>
  )
}

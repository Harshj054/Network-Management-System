import { useEffect, useState } from 'react'
import { Crosshair, MapPin, Pencil, Plus, Trash2, Wand2 } from 'lucide-react'
import api from '../../api'
import { ConfirmDialog } from '../ui'
import { deviceName } from '../../utils/device'

const KINDS = ['wan', 'mpls', 'vpn', 'internet', 'fiber', 'wireless', 'other']
const errText = (e, fallback) => {
  const d = e.response?.data?.detail
  return Array.isArray(d) ? d.map((x) => x.msg).join('; ') : d || fallback
}

function num(v) {
  if (v === '' || v == null) return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

/** Sites, site links and device placement for the Geo view (Task 7.2).
 *  `pick` is the last point clicked on the map while a pick was armed. */
export default function SitesPanel({ view, onChanged, armPick, picked, canEdit, isAdmin }) {
  const [form, setForm] = useState(null)
  const [link, setLink] = useState({ a: '', b: '', kind: 'wan', label: '' })
  const [devices, setDevices] = useState([])
  const [place, setPlace] = useState({ device: '', site: '', lat: '', lon: '' })
  const [msg, setMsg] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const [pickFor, setPickFor] = useState(null)

  useEffect(() => {
    if (!canEdit) return
    api.get('/devices').then((r) => setDevices(r.data)).catch(() => {})
  }, [canEdit])

  // Fill whichever form asked for a point on the map.
  useEffect(() => {
    if (!picked || !pickFor) return
    const t = setTimeout(() => {
      if (pickFor === 'site') setForm((f) => f && { ...f, latitude: picked.lat, longitude: picked.lon })
      if (pickFor === 'device') setPlace((p) => ({ ...p, lat: picked.lat, lon: picked.lon }))
      setPickFor(null)
    }, 0)
    return () => clearTimeout(t)
  }, [picked, pickFor])

  const pick = (what) => { setPickFor(what); armPick() }
  const sites = view?.sites || []
  const siteName = (id) => sites.find((s) => s.id === id)?.name || `#${id}`

  const saveSite = async () => {
    setMsg(null)
    const body = { name: form.name, code: form.code || null, address: form.address || null,
      description: form.description || null, latitude: num(form.latitude), longitude: num(form.longitude) }
    try {
      if (form.id) await api.put(`/geo/sites/${form.id}`, body)
      else await api.post('/geo/sites', body)
      setForm(null); onChanged()
    } catch (e) { setMsg({ error: errText(e, 'Could not save the site') }) }
  }

  const delSite = async () => {
    try { await api.delete(`/geo/sites/${deleting.id}`); setDeleting(null); onChanged() }
    catch (e) { setMsg({ error: errText(e, 'Delete failed') }); setDeleting(null) }
  }

  const addLink = async () => {
    setMsg(null)
    try {
      await api.post('/geo/site-links', { site_a_id: Number(link.a), site_b_id: Number(link.b), kind: link.kind, label: link.label || null })
      setLink({ a: '', b: '', kind: 'wan', label: '' }); onChanged()
    } catch (e) { setMsg({ error: errText(e, 'Could not link the sites') }) }
  }

  const delLink = async (id) => {
    try { await api.delete(`/geo/site-links/${id}`); onChanged() }
    catch (e) { setMsg({ error: errText(e, 'Delete failed') }) }
  }

  const placeDevice = async () => {
    setMsg(null)
    try {
      await api.put(`/geo/devices/${place.device}/location`, {
        site_id: place.site ? Number(place.site) : null, latitude: num(place.lat), longitude: num(place.lon),
      })
      setMsg({ ok: 'Device placed' }); onChanged()
    } catch (e) { setMsg({ error: errText(e, 'Could not place the device') }) }
  }

  const fromLocation = async () => {
    setMsg(null)
    try {
      const r = await api.post('/geo/devices/from-location')
      setMsg({ ok: `${r.data.coordinates_set} coordinates and ${r.data.sites_set} sites set from device locations` })
      onChanged()
    } catch (e) { setMsg({ error: errText(e, 'Could not read device locations') }) }
  }

  const onDevicePick = (id) => {
    const d = devices.find((x) => String(x.id) === id)
    setPlace({ device: id, site: d?.site_id ? String(d.site_id) : '', lat: d?.latitude ?? '', lon: d?.longitude ?? '' })
  }

  const section = { borderTop: '1px solid var(--border)', paddingTop: 10, marginTop: 10 }
  const manualLinks = (view?.site_links || []).filter((l) => l.manual)

  return (
    <div style={{ fontSize: 12.5 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <strong style={{ flex: 1 }}>Sites ({sites.length})</strong>
        {canEdit && (
          <button className="ui-btn ui-btn-sm" onClick={() => setForm({ name: '', code: '', address: '', description: '', latitude: '', longitude: '' })}>
            <Plus size={13} /> Site
          </button>
        )}
      </div>
      {form && (
        <div style={{ display: 'grid', gap: 6, marginTop: 8, padding: 8, border: '1px solid var(--border)', borderRadius: 8 }}>
          <input className="ui-input" placeholder="Name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} aria-label="Site name" />
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 2fr', gap: 6 }}>
            <input className="ui-input" placeholder="Code" value={form.code || ''} onChange={(e) => setForm({ ...form, code: e.target.value })} aria-label="Site code" />
            <input className="ui-input" placeholder="Address" value={form.address || ''} onChange={(e) => setForm({ ...form, address: e.target.value })} aria-label="Address" />
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr auto', gap: 6 }}>
            <input className="ui-input" placeholder="Latitude" value={form.latitude ?? ''} onChange={(e) => setForm({ ...form, latitude: e.target.value })} aria-label="Latitude" />
            <input className="ui-input" placeholder="Longitude" value={form.longitude ?? ''} onChange={(e) => setForm({ ...form, longitude: e.target.value })} aria-label="Longitude" />
            <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => pick('site')} title="Pick on map" aria-label="Pick on map"><Crosshair size={14} /></button>
          </div>
          {pickFor === 'site' && <span style={{ color: 'var(--accent-text)' }}>Click the map to place the site…</span>}
          <div style={{ display: 'flex', gap: 6, justifyContent: 'flex-end' }}>
            <button className="ui-btn ui-btn-sm" onClick={() => setForm(null)}>Cancel</button>
            <button className="ui-btn ui-btn-sm ui-btn-primary" onClick={saveSite} disabled={!form.name?.trim()}>Save</button>
          </div>
        </div>
      )}
      <div style={{ maxHeight: 220, overflow: 'auto', marginTop: 6 }}>
        {sites.map((s) => (
          <div key={s.id} style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '3px 0' }}>
            <MapPin size={12} style={{ color: s.latitude == null ? 'var(--text-muted)' : 'var(--accent-text)' }} />
            <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {s.name}{s.code ? ` (${s.code})` : ''}
            </span>
            <span style={{ color: 'var(--text-muted)' }}>{s.device_count}</span>
            {canEdit && <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => setForm({ ...s })} aria-label={`Edit ${s.name}`}><Pencil size={12} /></button>}
            {isAdmin && <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => setDeleting(s)} aria-label={`Delete ${s.name}`}><Trash2 size={12} /></button>}
          </div>
        ))}
      </div>

      <div style={section}>
        <strong>Site links</strong>
        {manualLinks.map((l) => (
          <div key={l.id} style={{ display: 'flex', gap: 6, alignItems: 'center', padding: '2px 0' }}>
            <span style={{ flex: 1 }}>{siteName(l.site_a_id)} ↔ {siteName(l.site_b_id)} <span style={{ color: 'var(--text-muted)' }}>{l.kind}{l.label ? ` · ${l.label}` : ''}</span></span>
            {canEdit && <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => delLink(l.id)} aria-label="Delete link"><Trash2 size={12} /></button>}
          </div>
        ))}
        {canEdit && sites.length > 1 && (
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 6, marginTop: 6 }}>
            <select className="ui-select" value={link.a} onChange={(e) => setLink({ ...link, a: e.target.value })} aria-label="From site">
              <option value="">From…</option>{sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
            <select className="ui-select" value={link.b} onChange={(e) => setLink({ ...link, b: e.target.value })} aria-label="To site">
              <option value="">To…</option>{sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
            <select className="ui-select" value={link.kind} onChange={(e) => setLink({ ...link, kind: e.target.value })} aria-label="Link kind">
              {KINDS.map((k) => <option key={k} value={k}>{k.toUpperCase()}</option>)}
            </select>
            <input className="ui-input" placeholder="Label" value={link.label} onChange={(e) => setLink({ ...link, label: e.target.value })} aria-label="Link label" />
            <button className="ui-btn ui-btn-sm" style={{ gridColumn: 'span 2' }} disabled={!link.a || !link.b || link.a === link.b} onClick={addLink}>
              <Plus size={13} /> Link sites
            </button>
          </div>
        )}
      </div>

      {canEdit && (
        <div style={section}>
          <strong>Place a device</strong>
          <div style={{ display: 'grid', gap: 6, marginTop: 6 }}>
            <select className="ui-select" value={place.device} onChange={(e) => onDevicePick(e.target.value)} aria-label="Device">
              <option value="">Choose a device…</option>
              {devices.map((d) => <option key={d.id} value={d.id}>{deviceName(d)} · {d.ip_address}</option>)}
            </select>
            <select className="ui-select" value={place.site} onChange={(e) => setPlace({ ...place, site: e.target.value })} aria-label="Site">
              <option value="">No site</option>{sites.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr auto', gap: 6 }}>
              <input className="ui-input" placeholder="Latitude (optional)" value={place.lat} onChange={(e) => setPlace({ ...place, lat: e.target.value })} aria-label="Device latitude" />
              <input className="ui-input" placeholder="Longitude" value={place.lon} onChange={(e) => setPlace({ ...place, lon: e.target.value })} aria-label="Device longitude" />
              <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => pick('device')} title="Pick on map" aria-label="Pick device position on map"><Crosshair size={14} /></button>
            </div>
            {pickFor === 'device' && <span style={{ color: 'var(--accent-text)' }}>Click the map to place the device…</span>}
            <button className="ui-btn ui-btn-sm ui-btn-primary" disabled={!place.device} onClick={placeDevice}>Save placement</button>
          </div>
          <button className="ui-btn ui-btn-sm" style={{ marginTop: 10, width: '100%' }} onClick={fromLocation}
            title="Use coordinates or site names written in each device's location (sysLocation). No online lookup.">
            <Wand2 size={13} /> Fill from device locations
          </button>
          <p style={{ color: 'var(--text-muted)', fontSize: 11, margin: '6px 0 0' }}>
            Coordinates can also be imported by CSV (latitude, longitude and site columns) from Inventory.
          </p>
        </div>
      )}
      {msg?.error && <p style={{ color: 'var(--danger)', margin: '8px 0 0' }}>{msg.error}</p>}
      {msg?.ok && <p style={{ color: 'var(--success)', margin: '8px 0 0' }}>{msg.ok}</p>}
      <ConfirmDialog open={!!deleting} onClose={() => setDeleting(null)} onConfirm={delSite}
        title={`Delete site ${deleting?.name}?`}
        message="Devices at this site keep their own coordinates and lose the site." confirmLabel="Delete" />
    </div>
  )
}

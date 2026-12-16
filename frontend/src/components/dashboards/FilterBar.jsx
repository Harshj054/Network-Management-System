import { useEffect, useState } from 'react'
import { X } from 'lucide-react'
import api from '../../api'
import { PERIODS } from './constants'

const DEVICE_TYPES = ['router', 'switch', 'firewall', 'access_point', 'server', 'pc', 'printer', 'phone', 'other']

const box = { display: 'flex', flexDirection: 'column', gap: 2, minWidth: 130 }
const lab = { fontSize: 11, color: 'var(--text-muted)' }

/**
 * Viewer filters. Shows only the keys the dashboard marks dynamic (period
 * always); fixed filters are listed read-only so the scope is never hidden.
 */
export default function FilterBar({ dynamic = [], fixed = {}, value, onChange }) {
  const keys = new Set(['period', ...dynamic])
  const [groups, setGroups] = useState([])
  const [sites, setSites] = useState([])

  useEffect(() => {
    if (keys.has('group_id')) api.get('/subnet-groups').then((r) => setGroups(r.data || [])).catch(() => {})
    if (keys.has('site_id')) {
      api.get('/geo/sites').then((r) => setSites(Array.isArray(r.data) ? r.data : r.data?.sites || [])).catch(() => {})
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dynamic.join(',')])

  const set = (k, v) => {
    const next = { ...value }
    if (v === '' || v == null) delete next[k]
    else next[k] = v
    onChange(next)
  }
  const sel = (k, opts, placeholder) => (
    <select className="ui-input" style={{ height: 30 }} value={value[k] ?? ''} onChange={(e) => set(k, e.target.value)}>
      <option value="">{placeholder}</option>
      {opts.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  )
  const text = (k, ph) => (
    <input className="ui-input" style={{ height: 30 }} value={value[k] ?? ''} placeholder={ph}
      onChange={(e) => set(k, e.target.value)} />
  )
  const fixedEntries = Object.entries(fixed || {}).filter(([, v]) => v !== '' && v != null)

  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', gap: 10, marginBottom: 12 }}>
      <label style={box}><span style={lab}>Period</span>
        {sel('period', PERIODS.map((p) => ({ value: p, label: p })), 'Widget default')}</label>
      {keys.has('group_id') && <label style={box}><span style={lab}>Device group</span>
        {sel('group_id', groups.map((g) => ({ value: String(g.id), label: g.name })), 'All groups')}</label>}
      {keys.has('site_id') && <label style={box}><span style={lab}>Site</span>
        {sel('site_id', sites.map((s) => ({ value: String(s.id), label: s.name })), 'All sites')}</label>}
      {keys.has('device_type') && <label style={box}><span style={lab}>Device type</span>
        {sel('device_type', DEVICE_TYPES.map((t) => ({ value: t, label: t.replace('_', ' ') })), 'All types')}</label>}
      {keys.has('vendor') && <label style={box}><span style={lab}>Vendor</span>{text('vendor', 'Any vendor')}</label>}
      {keys.has('location') && <label style={box}><span style={lab}>Location</span>{text('location', 'Any location')}</label>}
      {keys.has('device_ids') && <label style={box}><span style={lab}>Device IDs</span>{text('device_ids', 'e.g. 3,7,12')}</label>}
      {Object.keys(value).length > 0 && (
        <button type="button" className="ui-btn-ghost" style={{ height: 30, display: 'inline-flex', alignItems: 'center', gap: 4, padding: '0 8px', borderRadius: 6 }}
          onClick={() => onChange({})}><X size={13} /> Clear</button>
      )}
      {fixedEntries.length > 0 && (
        <span style={{ ...lab, alignSelf: 'center' }}>
          Fixed: {fixedEntries.map(([k, v]) => `${k} = ${Array.isArray(v) ? v.join(',') : v}`).join(' · ')}
        </span>
      )}
    </div>
  )
}

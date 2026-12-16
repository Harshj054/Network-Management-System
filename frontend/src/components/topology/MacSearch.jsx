import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Search, X } from 'lucide-react'
import api from '../../api'
import { fmtTime } from './linkLegend'

/** "Where is this MAC or IP?" — switch ports from the learned forwarding tables. */
export default function MacSearch() {
  const [q, setQ] = useState('')
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const boxRef = useRef(null)

  useEffect(() => {
    if (rows === null) return
    const close = (e) => { if (boxRef.current && !boxRef.current.contains(e.target)) setRows(null) }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [rows])

  const search = async (e) => {
    e.preventDefault()
    const term = q.trim()
    if (term.length < 2) return
    setBusy(true); setError(null)
    try {
      const res = await api.get('/topology/mac', { params: { q: term } })
      setRows(res.data)
    } catch (err) {
      setError(err.response?.data?.detail || 'Search failed'); setRows([])
    } finally { setBusy(false) }
  }

  return (
    <div ref={boxRef} style={{ position: 'relative' }}>
      <form onSubmit={search} style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
        <input className="ui-input" style={{ height: 28, width: 170, fontSize: 12 }}
          placeholder="Find MAC or IP…" value={q} onChange={(e) => setQ(e.target.value)}
          aria-label="Find a MAC or IP address on a switch port" />
        <button type="submit" className="ui-icon-btn ui-icon-btn-sm" disabled={busy}
          aria-label="Search forwarding tables" title="Search forwarding tables">
          <Search size={14} />
        </button>
      </form>
      {rows !== null && (
        <div role="dialog" aria-label="MAC locator results" style={{
          position: 'absolute', right: 0, top: 34, zIndex: 50, width: 440, maxHeight: 360, overflow: 'auto',
          background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 9,
          boxShadow: 'var(--elev-3)', padding: 10, fontSize: 12,
        }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 6 }}>
            <strong>{rows.length} match{rows.length === 1 ? '' : 'es'}</strong>
            <button className="ui-icon-btn ui-icon-btn-sm" onClick={() => setRows(null)} aria-label="Close"><X size={13} /></button>
          </div>
          {error && <div style={{ color: 'var(--danger)' }}>{error}</div>}
          {rows.length === 0 && !error && (
            <div style={{ color: 'var(--text-muted)' }}>
              Not in any forwarding table. Tables are learned by topology discovery from switches that answer BRIDGE-MIB.
            </div>
          )}
          {rows.length > 0 && (
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr style={{ color: 'var(--text-muted)', textAlign: 'left' }}>
                  <th>MAC / IP</th><th>Switch</th><th>Port</th><th>VLAN</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={i} style={{ borderTop: '1px solid var(--border)' }} title={`Last seen ${fmtTime(r.last_seen_at)}`}>
                    <td style={{ fontFamily: "'Fira Code',monospace", fontSize: 11, padding: '4px 0' }}>
                      {r.mac}{r.ip_address && <div style={{ color: 'var(--text-muted)' }}>{r.ip_address}</div>}
                    </td>
                    <td><Link to={`/inventory/${r.device_id}`}>{r.device}</Link></td>
                    <td>
                      {r.port || '—'}
                      <div style={{ fontSize: 10, color: r.edge_port ? 'var(--success)' : 'var(--text-muted)' }}>
                        {r.edge_port ? 'edge port' : `uplink · ${r.port_mac_count ?? '?'} MACs`}
                      </div>
                    </td>
                    <td>{r.vlan || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  )
}

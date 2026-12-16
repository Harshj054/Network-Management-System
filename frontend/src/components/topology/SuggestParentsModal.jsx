import { useEffect, useMemo, useState } from 'react'
import { GitBranch, X } from 'lucide-react'
import api from '../../api'
import { deviceName } from '../../utils/device'
import { Button, Callout, Modal, SearchInput, Tag, friendlyError, useToast } from '../ui'

/**
 * Suggest each device's upstream parent from the discovered links: pick the
 * core devices, walk outwards, and the neighbour one hop nearer the core is
 * the parent. Nothing is saved until Apply.
 */
export default function SuggestParentsModal({ onClose }) {
  const toast = useToast()
  const [devices, setDevices] = useState([])
  const [roots, setRoots] = useState([])
  const [search, setSearch] = useState('')
  const [result, setResult] = useState(null)
  const [picked, setPicked] = useState(() => new Set())
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => { api.get('/devices').then((r) => setDevices(r.data || [])).catch(() => {}) }, [])
  const byId = useMemo(() => Object.fromEntries(devices.map((d) => [d.id, d])), [devices])
  const q = search.trim().toLowerCase()
  const matches = q
    ? devices.filter((d) => !roots.includes(d.id) && (deviceName(d).toLowerCase().includes(q) || (d.ip_address || '').includes(q))).slice(0, 8)
    : []

  const run = async () => {
    setError('')
    setBusy(true)
    try {
      const r = await api.get('/topology/suggest-parents', { params: { root_ids: roots.join(',') } })
      setResult(r.data)
      setPicked(new Set(r.data.suggestions.filter((s) => s.changed).map((s) => s.device_id)))
    } catch (err) {
      setError(friendlyError(err, 'No suggestion could be worked out.'))
    } finally {
      setBusy(false)
    }
  }

  const apply = async () => {
    setError('')
    setBusy(true)
    try {
      const assignments = result.suggestions.filter((s) => picked.has(s.device_id))
        .map((s) => ({ device_id: s.device_id, parent_device_id: s.parent_device_id }))
      await api.post('/devices/bulk-parent', { assignments })
      toast.success('Parents set', `${assignments.length} device${assignments.length === 1 ? '' : 's'} updated.`)
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The parents could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  const togglePick = (id) => setPicked((s) => {
    const n = new Set(s)
    if (n.has(id)) n.delete(id)
    else n.add(id)
    return n
  })

  return (
    <Modal
      open onClose={onClose} size="lg" icon={GitBranch}
      title="Suggest upstream parents"
      description="Choose the core devices. Each other device's parent is its neighbour one hop nearer the core, from the discovered links."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          {result
            ? <Button variant="primary" onClick={apply} loading={busy} disabled={!picked.size}>Apply {picked.size}</Button>
            : <Button variant="primary" onClick={run} loading={busy} disabled={!roots.length}>Suggest</Button>}
        </>
      }
    >
      <div className="space-y-3">
        {error && <Callout tone="danger">{error}</Callout>}
        <div>
          <span className="ui-label">Core devices</span>
          <div className="flex flex-wrap gap-1.5 mb-2">
            {roots.length === 0 && <span className="ui-meta">None chosen yet.</span>}
            {roots.map((id) => (
              <Tag key={id} tone="accent">
                {byId[id] ? deviceName(byId[id]) : `#${id}`}
                <button type="button" aria-label="Remove" onClick={() => { setRoots(roots.filter((r) => r !== id)); setResult(null) }}
                        style={{ background: 'none', border: 0, cursor: 'pointer', color: 'inherit', padding: 0, marginLeft: 4 }}>
                  <X size={11} />
                </button>
              </Tag>
            ))}
          </div>
          <SearchInput value={search} onChange={setSearch} placeholder="Find a core router or switch…" />
          {matches.length > 0 && (
            <ul className="mt-1 text-[12.5px]" style={{ border: '1px solid var(--border)', borderRadius: 6 }}>
              {matches.map((d) => (
                <li key={d.id}>
                  <button type="button" className="w-full text-left px-3 py-1.5"
                          style={{ background: 'none', border: 0, cursor: 'pointer', color: 'var(--text-primary)' }}
                          onClick={() => { setRoots([...roots, d.id]); setSearch(''); setResult(null) }}>
                    {deviceName(d)} <span className="ui-meta">{d.ip_address}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        {result && (
          <>
            <p className="text-[12.5px]">
              {result.suggestions.length} device{result.suggestions.length === 1 ? '' : 's'} reached;
              {' '}{result.suggestions.filter((s) => s.changed).length} would change.
              {result.unreached > 0 && <> {result.unreached} not linked to the core are left as they are.</>}
            </p>
            <div style={{ maxHeight: 340, overflow: 'auto', border: '1px solid var(--border)', borderRadius: 6 }}>
              <table className="ui-table">
                <thead>
                  <tr>
                    <th style={{ width: 32 }} aria-label="Apply" />
                    <th scope="col">Device</th>
                    <th scope="col">Now</th>
                    <th scope="col">Suggested parent</th>
                    <th scope="col" style={{ width: 60 }}>Hops</th>
                  </tr>
                </thead>
                <tbody>
                  {result.suggestions.map((s) => (
                    <tr key={s.device_id} style={{ opacity: s.changed ? 1 : 0.6 }}>
                      <td><input type="checkbox" className="ui-check" checked={picked.has(s.device_id)}
                                 onChange={() => togglePick(s.device_id)} aria-label={`Apply for ${s.device}`} /></td>
                      <td className="ui-cell-primary">{s.device}<span className="ui-meta block">{s.ip_address}</span></td>
                      <td className="text-[12px]">
                        {s.current_parent_id ? (byId[s.current_parent_id] ? deviceName(byId[s.current_parent_id]) : `#${s.current_parent_id}`) : <span className="ui-meta">none</span>}
                      </td>
                      <td className="text-[12px]">{s.parent || <span className="ui-meta">none</span>}{!s.changed && <Tag className="ml-2">same</Tag>}</td>
                      <td className="ui-num">{s.hops}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Button size="sm" variant="ghost" onClick={() => setResult(null)}>Change core devices</Button>
          </>
        )}
      </div>
    </Modal>
  )
}

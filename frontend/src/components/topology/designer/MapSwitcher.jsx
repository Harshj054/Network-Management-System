import { useRef, useState } from 'react'
import { FilePlus2, Pencil, Trash2, Upload } from 'lucide-react'
import api from '../../../api'
import {
  Button, ConfirmDialog, Modal, SelectField, Switch, TextField, friendlyError, useToast,
} from '../../ui'
import { downloadBlob } from './shapes'

/**
 * Map switcher for the designed view (Task 7.1): choose, create, rename and
 * delete maps, and export or import them as XML (this system's format or a
 * draw.io file).
 */
export default function MapSwitcher({ maps, mapId, onSelect, onChanged, canEdit, canDelete, onImported }) {
  const toast = useToast()
  const [editing, setEditing] = useState(null) // {id?, name, description, color, grid}
  const [saving, setSaving] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [importing, setImporting] = useState(null) // {file, mode, name}
  const [busy, setBusy] = useState(false)
  const fileRef = useRef(null)
  const current = maps.find((m) => m.id === mapId)

  const openEdit = (m) => setEditing(m ? {
    id: m.id, name: m.name, description: m.description || '',
    color: m.background?.color || '', grid: m.background?.grid ?? true,
  } : { name: '', description: '', color: '', grid: true })

  const save = async () => {
    const body = {
      name: editing.name.trim(), description: editing.description.trim() || null,
      background: { ...(editing.color ? { color: editing.color } : {}), grid: !!editing.grid },
    }
    if (!body.name) return
    setSaving(true)
    try {
      const res = editing.id
        ? await api.put(`/topology/maps/${editing.id}`, body)
        : await api.post('/topology/maps', body)
      await onChanged(res.data.id)
      setEditing(null)
    } catch (err) {
      toast.error('Could not save the map', friendlyError(err, 'Please try again.'))
    } finally {
      setSaving(false)
    }
  }

  const remove = async () => {
    try {
      await api.delete(`/topology/maps/${mapId}`)
      setConfirmDelete(false)
      await onChanged(null)
    } catch (err) {
      setConfirmDelete(false)
      toast.error('Could not delete the map', friendlyError(err, 'Please try again.'))
    }
  }

  const exportAs = async (format) => {
    try {
      const res = await api.get(`/topology/maps/${mapId}/export`, { params: { format }, responseType: 'blob' })
      downloadBlob(res, `${current?.name || 'map'}.${format === 'drawio' ? 'drawio' : 'xml'}`)
    } catch (err) {
      toast.error('Could not export the map', friendlyError(err, 'Please try again.'))
    }
  }

  const runImport = async () => {
    const fd = new FormData()
    fd.append('file', importing.file)
    if (importing.mode === 'replace') fd.append('map_id', String(mapId))
    else if (importing.name.trim()) fd.append('name', importing.name.trim())
    setBusy(true)
    try {
      const res = await api.post('/topology/maps/import', fd)
      const r = res.data
      setImporting(null)
      toast.success(
        `Imported ${r.nodes} devices, ${r.edges} links and ${r.shapes} shapes`,
        [r.unmatched_devices ? `${r.unmatched_devices} devices were not found in inventory.` : '',
          r.out_of_scope ? `${r.out_of_scope} are outside your groups.` : '',
          r.dropped ? `${r.dropped} items could not be imported.` : ''].filter(Boolean).join(' ') || undefined,
      )
      await onImported(r.map_id)
    } catch (err) {
      toast.error('Could not import that file', friendlyError(err, 'Use an NMS map XML or a draw.io file.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex items-center gap-1.5 flex-wrap">
      <select
        className="ui-select"
        style={{ width: 'auto', minWidth: 150 }}
        aria-label="Map"
        value={mapId ?? ''}
        onChange={(e) => onSelect(Number(e.target.value))}
      >
        {maps.map((m) => (
          <option key={m.id} value={m.id}>{m.name} ({m.node_count + m.shape_count})</option>
        ))}
      </select>
      {canEdit && (
        <>
          <Button size="sm" variant="ghost" icon={Pencil} onClick={() => openEdit(current)} title="Rename or describe this map" aria-label="Edit map" />
          <Button size="sm" variant="ghost" icon={FilePlus2} onClick={() => openEdit(null)} title="New map" aria-label="New map" />
        </>
      )}
      {canDelete && maps.length > 1 && (
        <Button size="sm" variant="ghost" icon={Trash2} onClick={() => setConfirmDelete(true)} title="Delete this map" aria-label="Delete map" />
      )}
      <select
        className="ui-select"
        style={{ width: 'auto' }}
        aria-label="Export map"
        value=""
        onChange={(e) => { if (e.target.value) exportAs(e.target.value) }}
      >
        <option value="">Export…</option>
        <option value="nms">NMS map XML</option>
        <option value="drawio">draw.io (diagrams.net)</option>
      </select>
      {canEdit && (
        <>
          <input ref={fileRef} type="file" accept=".xml,.drawio,application/xml,text/xml" hidden
            onChange={(e) => {
              const f = e.target.files?.[0]
              if (f) setImporting({ file: f, mode: 'new', name: '' })
              e.target.value = ''
            }} />
          <Button size="sm" variant="ghost" icon={Upload} onClick={() => fileRef.current?.click()} title="Import an NMS map XML or a draw.io file">
            Import
          </Button>
        </>
      )}
      {current?.description && (
        <span className="ui-meta" title={current.description} style={{ maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {current.description}
        </span>
      )}

      <Modal
        open={!!editing}
        onClose={() => { if (!saving) setEditing(null) }}
        title={editing?.id ? 'Edit map' : 'New map'}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setEditing(null)} disabled={saving}>Cancel</Button>
            <Button onClick={save} loading={saving} disabled={!editing?.name?.trim()}>Save</Button>
          </>
        )}
      >
        {editing && (
          <div className="flex flex-col gap-3">
            <TextField label="Name" required maxLength={100} value={editing.name}
              onChange={(e) => setEditing({ ...editing, name: e.target.value })} />
            <TextField label="Description" maxLength={2000} value={editing.description}
              onChange={(e) => setEditing({ ...editing, description: e.target.value })} />
            <div className="flex items-center gap-3">
              <label className="text-[12.5px] flex items-center gap-2">
                Background
                <input type="color" value={editing.color || '#ffffff'}
                  onChange={(e) => setEditing({ ...editing, color: e.target.value })} />
              </label>
              {editing.color && (
                <Button size="sm" variant="ghost" onClick={() => setEditing({ ...editing, color: '' })}>Theme default</Button>
              )}
              <Switch label="Grid" checked={!!editing.grid} onChange={(v) => setEditing({ ...editing, grid: v })} />
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={!!importing}
        onClose={() => { if (!busy) setImporting(null) }}
        title="Import a map"
        description={importing?.file?.name}
        footer={(
          <>
            <Button variant="ghost" onClick={() => setImporting(null)} disabled={busy}>Cancel</Button>
            <Button onClick={runImport} loading={busy}>Import</Button>
          </>
        )}
      >
        {importing && (
          <div className="flex flex-col gap-3">
            <SelectField label="Into" value={importing.mode}
              onChange={(e) => setImporting({ ...importing, mode: e.target.value })}>
              <option value="new">A new map</option>
              <option value="replace">Replace “{current?.name}”</option>
            </SelectField>
            {importing.mode === 'new' && (
              <TextField label="Name" placeholder="Taken from the file" maxLength={100} value={importing.name}
                onChange={(e) => setImporting({ ...importing, name: e.target.value })} />
            )}
            <p className="ui-help m-0">
              Devices are matched to inventory by id and IP address (draw.io boxes by an IP or host name in
              their label). Anything else becomes a shape.
              {importing.mode === 'replace' && ' Everything on the current map is replaced.'}
            </p>
          </div>
        )}
      </Modal>

      <ConfirmDialog
        open={confirmDelete}
        onClose={() => setConfirmDelete(false)}
        onConfirm={remove}
        title={`Delete “${current?.name}”?`}
        message="Removes this map with its shapes and links. Devices stay in inventory."
        confirmLabel="Delete map"
        tone="danger"
      />
    </div>
  )
}

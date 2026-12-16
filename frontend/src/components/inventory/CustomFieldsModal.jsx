import { useEffect, useState } from 'react'
import { Plus, Pencil, Trash2, FileUp, XCircle, CheckCircle2 } from 'lucide-react'
import api from '../../api'
import {
  Modal, Button, TextField, SelectField, Checkbox, Callout, Tag, Value, SegmentedControl,
  ConfirmDialog, useToast, friendlyError,
} from '../ui'
import CsvColumnMapper from '../discovery/CsvColumnMapper'
import { parseCsvRows, hasHeader, buildMappedRows, mappingFromSuggestion } from '../discovery/csv'

const TYPES = [
  { value: 'text', label: 'Text' },
  { value: 'number', label: 'Number' },
  { value: 'boolean', label: 'Yes / no' },
  { value: 'date', label: 'Date' },
  { value: 'choice', label: 'Choice list' },
]
const EMPTY = {
  label: '', key: '', field_type: 'text', choices: '', csv_aliases: '',
  show_in_inventory: true, sort_order: 100,
}
const splitList = (s) => String(s || '').split(/[,\n]/).map((x) => x.trim()).filter(Boolean)
const fmt = (n) => Number(n || 0).toLocaleString()

/**
 * Custom inventory fields (Task 6.1): definitions (admins) and setting
 * values on existing devices from a CSV (admins and operators).
 */
export default function CustomFieldsModal({ open, onClose, onChanged, canEdit, canImport }) {
  const toast = useToast()
  const [tab, setTab] = useState(canEdit || !canImport ? 'fields' : 'import')
  const [fields, setFields] = useState([])
  const [loading, setLoading] = useState(true)
  const [form, setForm] = useState(null) // null = list, {} = editing
  const [formError, setFormError] = useState('')
  const [saving, setSaving] = useState(false)
  const [confirm, setConfirm] = useState(null)

  // Import
  const [table, setTable] = useState(null)
  const [targets, setTargets] = useState([])
  const [mapping, setMapping] = useState({})
  const [fileName, setFileName] = useState('')
  const [importError, setImportError] = useState('')
  const [importing, setImporting] = useState(false)
  const [result, setResult] = useState(null)

  const load = () => api.get('/inventory/fields')
    .then((r) => setFields(r.data))
    .catch(() => {})
    .finally(() => setLoading(false))
  useEffect(() => {
    if (!open) return
    let live = true
    api.get('/inventory/fields')
      .then((r) => { if (live) setFields(r.data) })
      .catch(() => {})
      .finally(() => { if (live) setLoading(false) })
    return () => { live = false }
  }, [open])

  const startEdit = (f) => {
    setFormError('')
    setForm(f ? {
      ...f, choices: (f.choices || []).join(', '), csv_aliases: (f.csv_aliases || []).join(', '),
    } : { ...EMPTY })
  }

  const save = async () => {
    setSaving(true)
    setFormError('')
    const body = {
      label: form.label.trim(),
      key: form.id ? form.key : (form.key.trim() || null),
      field_type: form.field_type,
      choices: form.field_type === 'choice' ? splitList(form.choices) : [],
      csv_aliases: splitList(form.csv_aliases),
      show_in_inventory: form.show_in_inventory,
      sort_order: Number(form.sort_order) || 0,
    }
    try {
      if (form.id) await api.put(`/inventory/fields/${form.id}`, body)
      else await api.post('/inventory/fields', body)
      toast.success(form.id ? 'Field saved' : 'Field added', body.label)
      setForm(null)
      load()
      onChanged?.()
    } catch (err) {
      setFormError(friendlyError(err, 'The field could not be saved.'))
    } finally {
      setSaving(false)
    }
  }

  const remove = async () => {
    const f = confirm
    setConfirm(null)
    try {
      await api.delete(`/inventory/fields/${f.id}`)
      toast.success('Field deleted', f.label)
      load()
      onChanged?.()
    } catch (err) {
      toast.error('Could not delete the field', friendlyError(err, 'Try again.'))
    }
  }

  const onFile = async (e) => {
    const file = e.target.files?.[0]
    setTable(null); setResult(null); setImportError(''); setMapping({})
    if (!file) { setFileName(''); return }
    setFileName(file.name)
    if (file.size > 5_000_000) { setImportError('The file is too large. Upload at most 5 MB.'); return }
    try {
      const rows = parseCsvRows(await file.text())
      if (!hasHeader(rows)) {
        setImportError('The first row must name the columns, for example: ip,location,asset_tag')
        return
      }
      const headers = rows[0]
      const r = await api.post('/inventory/fields/csv/preview', { headers })
      setTargets(r.data.targets || [])
      setMapping(mappingFromSuggestion(headers, r.data.mapping))
      setTable({ headers, rows: rows.slice(1) })
    } catch (err) {
      setImportError(friendlyError(err, 'The file could not be read.'))
    }
  }

  const built = table ? buildMappedRows(table.rows, mapping) : null
  const mappedTargets = Object.values(mapping).filter((t) => t && t !== 'ip')

  const runImport = async () => {
    setImporting(true)
    setImportError('')
    try {
      const r = await api.post('/inventory/fields/import', { rows: built.rows })
      setResult(r.data)
      onChanged?.()
    } catch (err) {
      setImportError(friendlyError(err, 'The import failed.'))
    } finally {
      setImporting(false)
    }
  }

  const footer = tab === 'fields'
    ? (form
      ? <>
          <Button variant="ghost" onClick={() => setForm(null)}>Cancel</Button>
          <Button variant="primary" onClick={save} loading={saving} disabled={!form.label.trim()}>
            {form.id ? 'Save field' : 'Add field'}
          </Button>
        </>
      : <Button onClick={onClose}>Close</Button>)
    : <>
        <Button variant="ghost" onClick={onClose}>Close</Button>
        <Button
          variant="primary" icon={FileUp} onClick={runImport} loading={importing}
          disabled={!built || !built.rows.length || !mappedTargets.length || built.errors.length > 0}
        >
          Import {built ? fmt(built.rows.length) : ''} rows
        </Button>
      </>

  return (
    <>
      <Modal open={open} onClose={onClose} title="Custom fields" size="lg" footer={footer}
        description="Your own inventory columns, set by hand, from a CSV, or from the columns of a discovery CSV.">
        {canEdit && canImport && (
          <div className="mb-4">
            <SegmentedControl
              ariaLabel="Custom fields section"
              value={tab}
              onChange={(v) => { setTab(v); setForm(null) }}
              items={[{ key: 'fields', label: 'Fields' }, { key: 'import', label: 'Import values from CSV' }]}
            />
          </div>
        )}

        {tab === 'fields' && !form && (
          <>
            {canEdit && (
              <div className="mb-3"><Button size="sm" icon={Plus} onClick={() => startEdit(null)}>Add field</Button></div>
            )}
            {loading ? <p className="ui-meta">Loading…</p> : fields.length === 0 ? (
              <p className="ui-meta">No custom fields yet.</p>
            ) : (
              <table className="ui-table">
                <thead>
                  <tr>
                    <th scope="col">Label</th><th scope="col">Key</th><th scope="col">Type</th>
                    <th scope="col">In list</th><th scope="col">Devices</th>
                    {canEdit && <th className="ui-cell-actions" scope="col">Actions</th>}
                  </tr>
                </thead>
                <tbody>
                  {fields.map((f) => (
                    <tr key={f.id}>
                      <td className="ui-cell-primary">{f.label}</td>
                      <td className="ui-cell-mono">{f.key}</td>
                      <td>
                        {TYPES.find((t) => t.value === f.field_type)?.label}
                        {f.field_type === 'choice' && <span className="ui-meta"> · {f.choices.join(', ')}</span>}
                      </td>
                      <td>{f.show_in_inventory ? 'Yes' : 'No'}</td>
                      <td className="ui-num">{fmt(f.used_by)}</td>
                      {canEdit && (
                        <td className="ui-cell-actions">
                          <span className="inline-flex gap-1">
                            <Button size="sm" variant="ghost" icon={Pencil} onClick={() => startEdit(f)}>Edit</Button>
                            <Button size="sm" variant="ghost" icon={Trash2} onClick={() => setConfirm(f)}>Delete</Button>
                          </span>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </>
        )}

        {tab === 'fields' && form && (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <TextField label="Label" required value={form.label} maxLength={80}
              onChange={(e) => setForm({ ...form, label: e.target.value })} />
            <TextField label="Key" value={form.key} disabled={Boolean(form.id)} maxLength={48}
              help={form.id ? 'A key cannot change.' : 'Lower-case letters, digits and _. Left empty, it is made from the label.'}
              onChange={(e) => setForm({ ...form, key: e.target.value })} />
            <SelectField label="Type" value={form.field_type}
              help={form.id && form.used_by ? 'Clear the values before changing the type.' : undefined}
              onChange={(e) => setForm({ ...form, field_type: e.target.value })}>
              {TYPES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
            </SelectField>
            <TextField label="Order" type="number" value={form.sort_order} min={0} max={10000}
              onChange={(e) => setForm({ ...form, sort_order: e.target.value })} />
            {form.field_type === 'choice' && (
              <TextField label="Choices" required value={form.choices} className="sm:col-span-2"
                help="Separated by commas." onChange={(e) => setForm({ ...form, choices: e.target.value })} />
            )}
            <TextField label="Other CSV header names" value={form.csv_aliases} className="sm:col-span-2"
              help="Separated by commas, e.g. “Asset no, Tag”. The key and label are always recognised."
              onChange={(e) => setForm({ ...form, csv_aliases: e.target.value })} />
            <Checkbox label="Show as an Inventory column" checked={form.show_in_inventory}
              onChange={(e) => setForm({ ...form, show_in_inventory: e.target.checked })} />
            {formError && <div className="sm:col-span-2"><Callout tone="danger" icon={XCircle}>{formError}</Callout></div>}
          </div>
        )}

        {tab === 'import' && (
          <div>
            <p className="ui-help mb-2">
              The first row names the columns. Rows are matched to devices already in inventory by IP
              address; addresses that are not in inventory are reported and skipped. Empty cells leave
              a value as it is.
            </p>
            <input type="file" accept=".csv,text/csv,text/plain" className="ui-input"
              aria-label="CSV file with a header row" onChange={onFile} />
            {fileName && table && (
              <p className="ui-help mt-2"><strong>{fileName}</strong> · {fmt(table.rows.length)} rows</p>
            )}
            {table && (
              <div className="mt-3">
                <CsvColumnMapper headers={table.headers} sample={table.rows[0] || []} targets={targets}
                  mapping={mapping} onChange={setMapping} />
              </div>
            )}
            {built?.errors.length > 0 && (
              <div className="mt-2"><Callout tone="danger" icon={XCircle}>
                {built.errors.slice(0, 5).join(' · ')}{built.errors.length > 5 && ` · +${built.errors.length - 5} more`}
              </Callout></div>
            )}
            {importError && <div className="mt-2"><Callout tone="danger" icon={XCircle}>{importError}</Callout></div>}
            {result && (
              <div className="mt-3">
                <Callout tone={result.error_count ? 'warning' : 'success'} icon={CheckCircle2}>
                  {fmt(result.updated)} device{result.updated === 1 ? '' : 's'} updated
                  {result.custom_values_changed > 0 && ` · ${fmt(result.custom_values_changed)} custom values changed`}
                  {result.sites_created > 0 && ` · ${fmt(result.sites_created)} sites created`}
                  {result.unknown_count > 0 && ` · ${fmt(result.unknown_count)} addresses not in inventory`}
                  {result.out_of_scope > 0 && ` · ${fmt(result.out_of_scope)} outside your groups`}
                  {result.error_count > 0 && ` · ${fmt(result.error_count)} rows with errors`}
                </Callout>
                {result.errors?.length > 0 && (
                  <ul className="ui-meta mt-2" style={{ paddingLeft: 16 }}>
                    {result.errors.slice(0, 10).map((e) => (
                      <li key={`${e.row}-${e.ip}`}>Row {e.row} ({e.ip}): {e.error}</li>
                    ))}
                  </ul>
                )}
                {result.unknown_ips?.length > 0 && (
                  <p className="ui-meta mt-2">
                    Not in inventory: <Value>{result.unknown_ips.slice(0, 10).join(', ')}</Value>
                    {result.unknown_count > 10 && <Tag className="ml-1">+{fmt(result.unknown_count - 10)}</Tag>}
                  </p>
                )}
              </div>
            )}
          </div>
        )}
      </Modal>
      <ConfirmDialog
        open={Boolean(confirm)}
        onClose={() => setConfirm(null)}
        onConfirm={remove}
        tone="danger"
        icon={Trash2}
        title={`Delete “${confirm?.label}”?`}
        confirmLabel="Delete field"
        message={`The field and its value on ${fmt(confirm?.used_by)} device${confirm?.used_by === 1 ? '' : 's'} are removed.`}
      />
    </>
  )
}

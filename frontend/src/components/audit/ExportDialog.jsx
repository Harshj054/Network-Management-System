import { useState } from 'react'
import { Download, FileText } from 'lucide-react'
import api from '../../api'
import {
  Modal, Button, SelectField, TextField, Callout, useToast, friendlyError,
} from '../ui'

/**
 * Issue a document for the device estate, or for one device.
 *
 * Deliberately not an instant download. The request goes through the same
 * pipeline as every other report: the file is stored, checksummed, pinned
 * to the audit chain head it was drawn against, and listed in the Reports
 * tab where it can be verified and fetched again. An export that only ever
 * existed in someone's Downloads folder cannot be shown later to be the one
 * that was issued, which is the whole point of exporting it for an audit.
 *
 * The cost is that it is not instant, and that is said on the dialog rather
 * than discovered.
 */

const FORMATS = [
  { value: 'pdf', label: 'PDF — the document you hand over' },
  { value: 'xlsx', label: 'Excel — one sheet per section' },
  { value: 'xml', label: 'XML — structured, for another system' },
]

export default function ExportDialog({
  open, onClose, scope, deviceId, deviceLabel, filters, matching, total,
}) {
  const toast = useToast()
  const [fmt, setFmt] = useState('pdf')
  const [title, setTitle] = useState('')
  const [busy, setBusy] = useState(false)

  const isDevice = scope === 'device'
  const filtered = Boolean(filters && Object.keys(filters).length)

  const submit = async () => {
    setBusy(true)
    try {
      const body = { kind: isDevice ? 'device' : 'estate', fmt }
      if (title.trim()) body.title = title.trim()
      if (isDevice) body.device_id = deviceId
      else if (filtered) body.filters = filters
      const r = await api.post('/audit/reports', body)
      toast.success(
        `${r.data.reference} queued`,
        'It will appear in the Reports tab when it is ready.'
      )
      onClose?.()
    } catch (err) {
      toast.error('Could not request the export',
        err?.response?.data?.detail || friendlyError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="md"
      icon={FileText}
      title={isDevice ? 'Export this device record' : 'Export the device estate'}
      description={isDevice
        ? deviceLabel
        : filtered
          ? `${(matching ?? 0).toLocaleString()} of ${(total ?? 0).toLocaleString()} devices match the current filters`
          : `All ${(total ?? 0).toLocaleString()} devices on record`}
      footer={
        <div className="flex items-center justify-end gap-2 w-full">
          <Button variant="ghost" onClick={onClose} disabled={busy}>Cancel</Button>
          <Button icon={Download} onClick={submit} loading={busy}>
            Issue the document
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-3">
        <SelectField
          label="Format" value={fmt}
          onChange={(e) => setFmt(e.target.value)}
        >
          {FORMATS.map((f) => (
            <option key={f.value} value={f.value}>{f.label}</option>
          ))}
        </SelectField>

        <TextField
          label="Title"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder={isDevice
            ? `Device record — ${deviceLabel || ''}`
            : 'Device estate report'}
        />

        {/* The filters go in the document, so the reader of a filtered
            export can see which subset it covers. A count without its
            filter cannot be read correctly later. */}
        {!isDevice && filtered && (
          <Callout tone="info">
            The current filters are recorded in the document, so it states
            which devices it covers rather than only how many.
          </Callout>
        )}

        <Callout tone="info">
          The document is generated in the background and listed in the
          Reports tab, with its checksum and the audit chain head it was
          drawn against, so it can be verified and downloaded again later.
        </Callout>
      </div>
    </Modal>
  )
}

import { useEffect, useMemo, useRef, useState } from 'react'
import { Plus, Radar, ShieldCheck, X } from 'lucide-react'
import api from '../../api'
import {
  Button, Callout, Checkbox, IconButton, SegmentedControl, StatusBadge, TableContainer, Tag, Value,
  friendlyError, useToast,
} from '../ui'
import { deviceAlias, deviceName } from '../../utils/device'
import { entryKindLabel, entryText, splitEntries } from './groupText'

const PREVIEW_DELAY_MS = 300
const SCAN_POLL_MS = 2000
const MAX_SUGGESTIONS = 8

/**
 * The list of what a group covers: subnets, ranges, addresses and devices, plus
 * exclusions. Asks the server what the list would contain as it changes, because
 * only the server knows the other groups it must not overlap.
 */
export default function EntriesEditor({ entries, onChange, groupId = null, onPreview, error }) {
  const toast = useToast()
  const [mode, setMode] = useState('ip')
  const [text, setText] = useState('')
  const [exclude, setExclude] = useState(false)
  const [devices, setDevices] = useState(null)
  const [lastPreview, setPreview] = useState(null)
  // Only meaningful while there is a list to describe.
  const preview = entries.length > 0 ? lastPreview : null
  const [previewError, setPreviewError] = useState('')
  const [showDevices, setShowDevices] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const pollRef = useRef(null)

  useEffect(() => () => clearTimeout(pollRef.current), [])

  // Fetch the inventory the first time someone looks for a specific device.
  useEffect(() => {
    if (mode !== 'device' || devices) return
    api.get('/devices').then((r) => setDevices(r.data)).catch(() => setDevices([]))
  }, [mode, devices])

  const body = useMemo(() => JSON.stringify({
    group_id: groupId,
    entries: entries.map((e) => (e.device_id
      ? { device_id: e.device_id, exclude: Boolean(e.exclude) }
      : { value: e.value, exclude: Boolean(e.exclude) })),
  }), [entries, groupId])

  useEffect(() => {
    if (entries.length === 0) {
      onPreview?.(null)
      return undefined
    }
    let cancelled = false
    const t = setTimeout(async () => {
      try {
        const r = await api.post('/subnet-groups/preview', JSON.parse(body))
        if (cancelled) return
        setPreview(r.data)
        setPreviewError('')
        onPreview?.(r.data)
      } catch (err) {
        if (cancelled) return
        setPreviewError(friendlyError(err, 'These entries could not be checked.'))
        onPreview?.(null)
      }
    }, PREVIEW_DELAY_MS)
    return () => { cancelled = true; clearTimeout(t) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [body, refresh])

  const addText = () => {
    const parts = splitEntries(text)
    if (parts.length === 0) return
    const existing = new Set(entries.map((e) => `${e.value}|${Boolean(e.exclude)}`))
    const fresh = parts
      .filter((value) => !existing.has(`${value}|${exclude}`))
      .map((value) => ({ value, exclude }))
    onChange([...entries, ...fresh])
    setText('')
  }

  const addDevice = (device) => {
    if (!entries.some((e) => e.device_id === device.id && Boolean(e.exclude) === exclude)) {
      onChange([...entries, {
        device_id: device.id,
        device_label: deviceAlias(device) ? `${deviceName(device)} (${device.ip_address})` : device.ip_address,
        exclude,
      }])
    }
    setText('')
  }

  const suggestions = useMemo(() => {
    const q = text.trim().toLowerCase()
    if (mode !== 'device' || !q || !devices) return []
    return devices
      .filter((d) => (
        d.ip_address.includes(q)
        || (d.display_name || '').toLowerCase().includes(q)
        || (d.hostname || '').toLowerCase().includes(q)
      ))
      .slice(0, MAX_SUGGESTIONS)
  }, [mode, text, devices])

  const scanTargets = (preview?.entries || [])
    .filter((e) => !e.exclude && !e.error && e.value)
    .map((e) => e.value)

  const scan = async () => {
    setScanning(true)
    try {
      await api.post('/discovery/scan', { subnet: scanTargets.join(',') })
    } catch (err) {
      setScanning(false)
      toast.error('Could not start the scan', friendlyError(err))
      return
    }
    const poll = async () => {
      try {
        const r = await api.get('/discovery/scan/status')
        if (r.data.running) {
          pollRef.current = setTimeout(poll, SCAN_POLL_MS)
          return
        }
        setRefresh((n) => n + 1)
        toast.success('Scan finished')
      } catch (err) {
        toast.error('Could not read the scan status', friendlyError(err))
      }
      setScanning(false)
    }
    poll()
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <span className="text-[12.5px] font-medium" style={{ color: 'var(--text-secondary)' }}>
          What this group covers
        </span>
        <SegmentedControl
          ariaLabel="Entry type"
          value={mode}
          onChange={(next) => { setMode(next); setText('') }}
          items={[
            { key: 'ip', label: 'IP addresses' },
            { key: 'device', label: 'Specific device' },
          ]}
        />
      </div>

      {mode === 'ip' ? (
        <div className="flex items-start gap-2">
          <textarea
            className="ui-textarea flex-1"
            rows={2}
            aria-label="IP addresses to add"
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); addText() }
            }}
            placeholder={'192.168.2.0/24 or 192.168.2.3-16 or 192.168.2.50\nPaste several, one per line'}
          />
          <Button icon={Plus} onClick={addText}>Add</Button>
        </div>
      ) : (
        <div>
          <input
            className="ui-input"
            aria-label="Search for a device"
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="Search by name or IP. The device stays in this group if its IP changes."
            autoComplete="off"
          />
          {suggestions.length > 0 && (
            <ul className="subnet-suggest" aria-label="Matching devices">
              {suggestions.map((d) => (
                <li key={d.id}>
                  <button type="button" onClick={() => addDevice(d)}>
                    <span className="ui-num">{d.ip_address}</span>
                    <span className="ui-meta truncate">{deviceAlias(d) || 'No name'}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {text.trim() && devices && suggestions.length === 0 && (
            <p className="ui-help">No device matches that.</p>
          )}
        </div>
      )}

      <Checkbox
        label="Add as an exclusion"
        description="Leave these out of the group, even if they fall inside a subnet or range above."
        checked={exclude}
        onChange={(e) => setExclude(e.target.checked)}
      />

      {error && <Callout tone="danger" icon={ShieldCheck}>{error}</Callout>}
      {previewError && <Callout tone="danger" icon={ShieldCheck}>{previewError}</Callout>}

      {entries.length > 0 && (
        <ul className="subnet-entries" aria-label="Entries in this group">
          {entries.map((entry, i) => {
            const info = preview?.entries?.[i]
            const shown = info && !info.error ? info : entry
            // Something invalid is shown as typed, so it can be recognised.
            const label = info?.error ? entry.value : entryText(shown)
            return (
              <li key={`${entry.device_id ?? entry.value}-${Boolean(entry.exclude)}`} data-error={info?.error ? 'true' : undefined}>
                <Tag>{info && !info.error ? entryKindLabel(info.kind) : (entry.device_id ? 'Device' : 'Entry')}</Tag>
                {entry.exclude && <Tag>Exclude</Tag>}
                <span className="subnet-entry-text ui-num">{label}</span>
                <span className="ui-meta subnet-entry-count">
                  {info?.error ? (
                    <span style={{ color: 'var(--danger)' }}>{info.error}</span>
                  ) : info ? (
                    `${info.address_count != null ? `${info.address_count.toLocaleString()} address${info.address_count === 1 ? '' : 'es'}, ` : ''}`
                    + `${info.device_count} known device${info.device_count === 1 ? '' : 's'}`
                  ) : null}
                </span>
                <IconButton
                  icon={X}
                  size="sm"
                  label={`Remove ${label}`}
                  onClick={() => onChange(entries.filter((_, n) => n !== i))}
                />
              </li>
            )
          })}
        </ul>
      )}

      {preview?.conflicts?.length > 0 && (
        <Callout tone="danger" icon={ShieldCheck}>
          An address can only belong to one group. Remove or exclude these:
          <ul className="mt-1 mb-0 pl-4" style={{ listStyle: 'disc' }}>
            {preview.conflicts.slice(0, 6).map((c) => <li key={c}>{c}</li>)}
          </ul>
          {preview.conflicts.length > 6 && `And ${preview.conflicts.length - 6} more.`}
        </Callout>
      )}

      {preview && (
        <div className="flex items-center justify-between gap-3 flex-wrap">
          <span className="text-[12.5px]" style={{ color: 'var(--text-primary)' }}>
            Total: {preview.device_count} known device{preview.device_count === 1 ? '' : 's'}
            <span className="ui-meta">{` in ${preview.address_count.toLocaleString()} address${preview.address_count === 1 ? '' : 'es'}`}</span>
          </span>
          <span className="flex items-center gap-1">
            {scanTargets.length > 0 && (
              <Button size="sm" variant="ghost" icon={Radar} loading={scanning} onClick={scan}>
                {scanning ? 'Scanning…' : 'Scan these addresses'}
              </Button>
            )}
            {preview.device_count > 0 && (
              <Button size="sm" variant="ghost" onClick={() => setShowDevices((v) => !v)}>
                {showDevices ? 'Hide devices' : 'Preview devices'}
              </Button>
            )}
          </span>
        </div>
      )}

      {showDevices && preview && preview.device_count > 0 && (
        <TableContainer maxHeight="200px">
          <table className="ui-table">
            <thead>
              <tr>
                <th scope="col">IP address</th>
                <th scope="col">Name</th>
                <th scope="col">Status</th>
              </tr>
            </thead>
            <tbody>
              {preview.devices.map((d) => (
                <tr key={d.id}>
                  <td className="ui-num ui-cell-primary">{d.ip_address}</td>
                  <td><Value>{deviceAlias(d)}</Value></td>
                  <td><StatusBadge status={d.status} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableContainer>
      )}
    </div>
  )
}

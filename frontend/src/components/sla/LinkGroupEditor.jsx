import { useEffect, useState } from 'react'
import { Cable, Plus, Save, X } from 'lucide-react'
import api from '../../api'
import { deviceName } from '../../utils/device'
import {
  Button, Callout, IconButton, Modal, SelectField, Switch, TextField, friendlyError, useToast,
} from '../ui'

/* Create or edit a link group (Task 3.3): two to eight circuits, one primary. */

const BLANK_MEMBER = { device_id: '', interface: '', role: 'primary', isp_name: '', circuit_id: '', target_pct: '' }

function fromGroup(g) {
  return {
    name: g.name, site: g.site || '', description: g.description || '', enabled: g.enabled,
    period: g.period, combined_target_pct: g.combined_target_pct ?? '',
    alarm_all_down: g.alarm_all_down, down_severity: g.down_severity,
    members: g.members.map((m) => ({
      device_id: String(m.device_id), interface: m.interface, role: m.role,
      isp_name: m.isp_name || '', circuit_id: m.circuit_id || '', target_pct: m.target_pct ?? '',
    })),
  }
}

const BLANK = {
  name: '', site: '', description: '', enabled: true, period: 'month', combined_target_pct: '99.9',
  alarm_all_down: true, down_severity: 'critical',
  members: [{ ...BLANK_MEMBER }, { ...BLANK_MEMBER, role: 'secondary' }],
}

function toBody(f) {
  return {
    name: f.name.trim(), site: f.site.trim() || null, description: f.description.trim() || null,
    enabled: f.enabled, period: f.period,
    combined_target_pct: f.combined_target_pct === '' ? null : Number(f.combined_target_pct),
    alarm_all_down: f.alarm_all_down, down_severity: f.down_severity,
    members: f.members.map((m) => ({
      device_id: Number(m.device_id), interface: m.interface, role: m.role,
      isp_name: m.isp_name.trim() || null, circuit_id: m.circuit_id.trim() || null,
      target_pct: m.target_pct === '' ? null : Number(m.target_pct),
    })),
  }
}

function MemberRow({ m, i, devices, onChange, onRemove, canRemove }) {
  const [ifaces, setIfaces] = useState([])
  useEffect(() => {
    if (!m.device_id) return
    let live = true
    api.get('/link-groups/interfaces', { params: { device_id: m.device_id } })
      .then((r) => { if (live) setIfaces(r.data || []) })
      .catch(() => { if (live) setIfaces([]) })
    return () => { live = false }
  }, [m.device_id])
  const shown = m.device_id ? ifaces : []
  const known = shown.some((x) => x.interface === m.interface)
  return (
    <div className="rounded p-3 space-y-2" style={{ border: '1px solid var(--border)' }}>
      <div className="grid gap-2 items-end" style={{ gridTemplateColumns: '120px 1.4fr 1.4fr 32px' }}>
        <SelectField label="Role" value={m.role} onChange={(e) => onChange(i, 'role', e.target.value)}>
          <option value="primary">Primary</option>
          <option value="secondary">Secondary</option>
          <option value="backup">Backup</option>
        </SelectField>
        <SelectField label="Device" required value={m.device_id}
                     onChange={(e) => { onChange(i, 'device_id', e.target.value); onChange(i, 'interface', '') }}>
          <option value="">Choose…</option>
          {devices.map((d) => <option key={d.id} value={d.id}>{deviceName(d)} ({d.ip_address})</option>)}
        </SelectField>
        <SelectField label="Interface" required value={m.interface} disabled={!m.device_id}
                     onChange={(e) => onChange(i, 'interface', e.target.value)}>
          <option value="">{m.device_id && !shown.length ? 'No interfaces seen' : 'Choose…'}</option>
          {!known && m.interface && <option value={m.interface}>{m.interface}</option>}
          {shown.map((x) => (
            <option key={x.interface} value={x.interface}>{x.interface}{x.state ? ` — ${x.state}` : ''}</option>
          ))}
        </SelectField>
        <IconButton icon={X} label="Remove link" onClick={() => onRemove(i)} disabled={!canRemove} />
      </div>
      <div className="grid grid-cols-3 gap-2">
        <TextField label="ISP" value={m.isp_name} maxLength={120} onChange={(e) => onChange(i, 'isp_name', e.target.value)} />
        <TextField label="Circuit ID" value={m.circuit_id} maxLength={120} onChange={(e) => onChange(i, 'circuit_id', e.target.value)} />
        <TextField label="ISP SLA %" type="number" step="0.001" min={0} max={100} value={m.target_pct}
                   onChange={(e) => onChange(i, 'target_pct', e.target.value)} help="Contracted availability of this circuit." />
      </div>
    </div>
  )
}

export default function LinkGroupEditor({ group, onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(() => (group ? fromGroup(group) : BLANK))
  const [devices, setDevices] = useState([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))

  useEffect(() => {
    api.get('/devices').then((r) => setDevices(r.data || [])).catch(() => {})
  }, [])

  const setMember = (i, k, v) => setForm((f) => ({
    ...f, members: f.members.map((m, j) => (j === i ? { ...m, [k]: v } : m)),
  }))

  const save = async () => {
    setError('')
    if (!form.name.trim()) return setError('Give the group a name.')
    if (form.members.some((m) => !m.device_id || !m.interface)) return setError('Choose a device and interface for every link.')
    if (!form.members.some((m) => m.role === 'primary')) return setError('Mark one link as primary.')
    setBusy(true)
    try {
      const body = toBody(form)
      if (group) await api.put(`/link-groups/${group.id}`, body)
      else await api.post('/link-groups', body)
      toast.success(group ? 'Link group saved' : 'Link group created')
      onSaved?.()
      onClose()
    } catch (err) {
      setError(friendlyError(err, 'The link group could not be saved.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open onClose={onClose} size="lg" icon={Cable}
      title={group ? `Edit “${group.name}”` : 'New link group'}
      description="The circuits that serve one site. Combined downtime is when every one is down; each circuit is also measured on its own for its ISP."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon={Save} onClick={save} loading={busy}>{group ? 'Save group' : 'Create group'}</Button>
        </>
      }
    >
      <div className="space-y-4">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-3 gap-3">
          <TextField label="Name" required value={form.name} maxLength={120} onChange={(e) => set('name', e.target.value)}
                     placeholder="e.g. Pune branch WAN" />
          <TextField label="Site" value={form.site} maxLength={120} onChange={(e) => set('site', e.target.value)} />
          <SelectField label="Period" value={form.period} onChange={(e) => set('period', e.target.value)}>
            <option value="week">Week</option>
            <option value="month">Month</option>
            <option value="quarter">Quarter</option>
          </SelectField>
        </div>
        <TextField label="Description" value={form.description} maxLength={2000} onChange={(e) => set('description', e.target.value)} />
        <div className="grid grid-cols-3 gap-3 items-end">
          <TextField label="Combined target %" type="number" step="0.001" min={0} max={100}
                     value={form.combined_target_pct} onChange={(e) => set('combined_target_pct', e.target.value)}
                     help="Internal: share of time at least one link was up." />
          <SelectField label="“All links down” severity" value={form.down_severity}
                       onChange={(e) => set('down_severity', e.target.value)}>
            <option value="critical">Critical</option>
            <option value="major">Major</option>
            <option value="minor">Minor</option>
            <option value="warning">Warning</option>
          </SelectField>
          <div className="flex flex-col gap-2 pb-1">
            <Switch checked={form.alarm_all_down} onChange={(v) => set('alarm_all_down', v)} label="Alarm when all links are down" />
            <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />
          </div>
        </div>

        <div className="space-y-2">
          <div className="flex items-center gap-2">
            <span className="ui-label m-0">Links</span>
            <Button size="sm" variant="ghost" icon={Plus} disabled={form.members.length >= 8}
                    onClick={() => set('members', [...form.members, { ...BLANK_MEMBER, role: 'backup' }])}>Add link</Button>
          </div>
          {form.members.map((m, i) => (
            <MemberRow key={i} m={m} i={i} devices={devices} onChange={setMember}
                       canRemove={form.members.length > 2}
                       onRemove={(j) => set('members', form.members.filter((_, k) => k !== j))} />
          ))}
        </div>
      </div>
    </Modal>
  )
}

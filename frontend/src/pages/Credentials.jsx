import { deviceName } from '../utils/device'
import { useState, useEffect, useMemo, useCallback } from 'react'
import api from '../api'
import { Plus, KeyRound, ShieldCheck, Trash2, Lock, Server, Link2, History } from 'lucide-react'
import DeviceLinkPicker from '../components/credentials/DeviceLinkPicker'
import ObjectHistory from '../components/audit/ObjectHistory'
import { conflictsFor } from '../components/credentials/sshConflicts'
import {
  PageHeader, Button, Card, SearchInput, SegmentedControl, Tag, Value,
  TableContainer, TableToolbar, TableFooter, EmptyState, ErrorState, Callout,
  TableSkeleton, Modal, ConfirmDialog, ActionMenu, TextField, SelectField,
  PasswordField, useToast, friendlyError,
} from '../components/ui'

const TYPE_LABELS = {
  snmp_v2c: 'SNMP v2c', snmp_v3: 'SNMP v3', ssh: 'SSH',
  vcenter: 'VMware vCenter/ESXi', prism: 'Nutanix Prism', xapi: 'Citrix XAPI', proxmox: 'Proxmox VE API token', winrm: 'Hyper-V (WinRM)', cisco_eox: 'Cisco EoX API',
}
/* Phase 8: API logins for hypervisor managers and the Cisco EoX service.
   All store a username and a password; EoX calls them client ID and secret. */
const API_TYPES = ['vcenter', 'prism', 'xapi', 'proxmox', 'winrm', 'cisco_eox']
const EMPTY_FORM = {
  name: '', type: 'ssh', username: '', password: '', community_string: '',
  security_level: 'authPriv', auth_protocol: 'SHA', priv_protocol: 'AES', priv_password: '',
  context_name: '',
}
// SNMPv3 (Task 6.1). "C" privacy variants use Cisco's AES key extension.
const V3_LEVELS = [
  { value: 'noAuthNoPriv', label: 'No authentication, no privacy' },
  { value: 'authNoPriv', label: 'Authentication, no privacy' },
  { value: 'authPriv', label: 'Authentication and privacy' },
]
const AUTH_PROTOCOLS = ['MD5', 'SHA', 'SHA224', 'SHA256', 'SHA384', 'SHA512']
const PRIV_PROTOCOLS = ['DES', '3DES', 'AES', 'AES192', 'AES256', 'AES192C', 'AES256C']

/** The request body for the chosen type: v3 fields only for v3. */
function credentialBody(form) {
  const base = { name: form.name, type: form.type, username: form.username || null }
  if (form.type === 'ssh' || API_TYPES.includes(form.type)) return { ...base, password: form.password || null }
  if (form.type === 'snmp_v2c') return { ...base, username: null, community_string: form.community_string || null }
  const level = form.security_level
  return {
    ...base,
    security_level: level,
    auth_protocol: level === 'noAuthNoPriv' ? null : form.auth_protocol,
    password: level === 'noAuthNoPriv' ? null : (form.password || null),
    priv_protocol: level === 'authPriv' ? form.priv_protocol : null,
    priv_password: level === 'authPriv' ? (form.priv_password || null) : null,
    context_name: form.context_name || null,
  }
}

export default function Credentials() {
  const [creds, setCreds] = useState([])
  const [devices, setDevices] = useState([])
  const [historyFor, setHistoryFor] = useState(null)
  const [showModal, setShowModal] = useState(false)
  const [form, setForm] = useState(EMPTY_FORM)
  const [formError, setFormError] = useState('')
  const [saving, setSaving] = useState(false)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(false)
  const [search, setSearch] = useState('')
  const [typeFilter, setTypeFilter] = useState('all')
  const [confirmDelete, setConfirmDelete] = useState(null)
  const [deleting, setDeleting] = useState(false)
  // Devices chosen in the create dialog, before the profile exists.
  const [newDeviceIds, setNewDeviceIds] = useState([])
  // The profile whose assignments are being edited from the table.
  const [assignFor, setAssignFor] = useState(null)
  const [assignIds, setAssignIds] = useState([])
  const [assignSaving, setAssignSaving] = useState(false)
  const [assignError, setAssignError] = useState('')
  const toast = useToast()

  const load = useCallback(() => {
    setLoading(true)
    Promise.all([
      api.get('/credentials').then((r) => { setCreds(r.data); setLoadError(false) }).catch(() => setLoadError(true)),
      // Used only to show which assets a profile is attached to.
      api.get('/devices').then((r) => setDevices(r.data)).catch(() => {}),
    ]).finally(() => setLoading(false))
  }, [])

  useEffect(() => { load() }, [load])

  // credential id → device names it is assigned to
  const assignments = useMemo(() => {
    const map = {}
    for (const d of devices) {
      for (const c of d.credentials || []) {
        if (!map[c.id]) map[c.id] = []
        map[c.id].push(deviceName(d))
      }
    }
    return map
  }, [devices])

  const handleAdd = async (e) => {
    e?.preventDefault()
    setFormError('')
    setSaving(true)
    try {
      const created = await api.post('/credentials', credentialBody(form))
      /* Attaching is a second call on purpose: it keeps one code path for
         assignment, so the create dialog and the table action cannot drift
         apart in how they resolve SSH conflicts. */
      let summary = ''
      if (form.type === 'ssh' && newDeviceIds.length > 0) {
        const res = await api.put(`/credentials/${created.data.id}/devices`, { device_ids: newDeviceIds })
        summary = ` ${reportAssign(res, form.name)}.`
      }
      setShowModal(false)
      setForm(EMPTY_FORM)
      setNewDeviceIds([])
      load()
      toast.success('Credential created', `"${form.name}" is stored encrypted and ready to use.${summary}`)
    } catch (err) {
      setFormError(friendlyError(err, 'The credential profile could not be created.'))
    } finally {
      setSaving(false)
    }
  }

  /* The endpoint reports which devices lost a different SSH profile. Saying
     so is the point of the warning in the picker -- staying silent here would
     make the displacement invisible once it had happened. */
  const reportAssign = (res, name) => {
    const r = res?.data || {}
    const bits = []
    if (r.attached?.length) bits.push(`${r.attached.length} attached`)
    if (r.detached?.length) bits.push(`${r.detached.length} detached`)
    if (r.replaced?.length) {
      bits.push(`${r.replaced.length} replaced`)
      toast.info?.(
        'Existing SSH profiles replaced',
        r.replaced.map((x) => `${x.device}: ${x.previous_credential} → ${name}`).join(', ')
      )
    }
    return bits.join(', ') || 'no changes'
  }

  const openAssign = async (cred) => {
    setAssignError('')
    setAssignFor(cred)
    setAssignIds([])
    try {
      const r = await api.get(`/credentials/${cred.id}/devices`)
      setAssignIds(r.data)
    } catch (err) {
      setAssignError(friendlyError(err, 'Could not load the current assignment.'))
    }
  }

  const handleAssign = async () => {
    if (!assignFor) return
    setAssignError('')
    setAssignSaving(true)
    try {
      const res = await api.put(`/credentials/${assignFor.id}/devices`, { device_ids: assignIds })
      const summary = reportAssign(res, assignFor.name)
      setAssignFor(null)
      load()
      toast.success('Devices updated', `"${assignFor.name}": ${summary}.`)
    } catch (err) {
      setAssignError(friendlyError(err, 'The assignment could not be saved.'))
    } finally {
      setAssignSaving(false)
    }
  }

  const handleDelete = async () => {
    if (!confirmDelete) return
    setDeleting(true)
    try {
      await api.delete(`/credentials/${confirmDelete.id}`)
      toast.success('Credential deleted', `"${confirmDelete.name}" was removed.`)
      setConfirmDelete(null)
      load()
    } catch (err) {
      toast.error('Unable to delete credential', friendlyError(err))
    } finally {
      setDeleting(false)
    }
  }

  const typeCounts = useMemo(() => ({
    all: creds.length,
    ssh: creds.filter((c) => c.type === 'ssh').length,
    snmp_v2c: creds.filter((c) => c.type === 'snmp_v2c').length,
    snmp_v3: creds.filter((c) => c.type === 'snmp_v3').length,
    api: creds.filter((c) => API_TYPES.includes(c.type)).length,
  }), [creds])

  const filtered = useMemo(() => {
    let list = creds
    if (typeFilter === 'api') list = list.filter((c) => API_TYPES.includes(c.type))
    else if (typeFilter !== 'all') list = list.filter((c) => c.type === typeFilter)
    if (search.trim()) {
      const q = search.toLowerCase()
      list = list.filter((c) =>
        c.name.toLowerCase().includes(q) ||
        (c.username || '').toLowerCase().includes(q) ||
        (TYPE_LABELS[c.type] || c.type).toLowerCase().includes(q)
      )
    }
    return list
  }, [creds, search, typeFilter])

  const hasFilters = Boolean(search.trim()) || typeFilter !== 'all'
  const clearFilters = () => { setSearch(''); setTypeFilter('all') }
  const needsUser = form.type === 'ssh' || API_TYPES.includes(form.type)
  const isEox = form.type === 'cisco_eox'
  const isProxmox = form.type === 'proxmox'
  const isWinrm = form.type === 'winrm'
  const needsCommunity = form.type === 'snmp_v2c'
  const isV3 = form.type === 'snmp_v3'
  const newConflicts = useMemo(
    () => (form.type === 'ssh' ? conflictsFor(devices, newDeviceIds, null) : []),
    [devices, newDeviceIds, form.type]
  )
  const assignConflicts = useMemo(
    () => (assignFor ? conflictsFor(devices, assignIds, assignFor.id) : []),
    [devices, assignIds, assignFor]
  )

  return (
    <>
      <div className="anim-fade-up flex flex-col flex-1 min-h-0">
        <PageHeader
          title="Credentials"
          subtitle="Encrypted credential profiles used for polling, discovery and SSH access"
          actions={
            <Button variant="primary" icon={Plus} onClick={() => setShowModal(true)}>
              Add credential
            </Button>
          }
        />

        <Card className="p-3.5 mb-4 flex items-center gap-3">
          <span
            className="flex items-center justify-center shrink-0"
            style={{ width: 30, height: 30, borderRadius: 'var(--r-md)', background: 'var(--success-dim)', color: 'var(--success)' }}
          >
            <ShieldCheck size={16} aria-hidden="true" />
          </span>
          <p className="text-[12.5px] leading-snug" style={{ color: 'var(--text-secondary)' }}>
            Secrets are encrypted at rest and never returned to the browser. This console shows metadata only —
            passwords, keys and community strings cannot be read back after they are saved.
          </p>
        </Card>

        <TableToolbar>
          <SearchInput
            value={search}
            onChange={setSearch}
            placeholder="Search by profile name or username…"
            className="flex-1 min-w-[240px] max-w-md"
          />
          <SegmentedControl
            ariaLabel="Filter by credential type"
            value={typeFilter}
            onChange={setTypeFilter}
            items={[
              { key: 'all', label: 'All', count: typeCounts.all },
              { key: 'ssh', label: 'SSH', count: typeCounts.ssh },
              { key: 'snmp_v2c', label: 'SNMP v2c', count: typeCounts.snmp_v2c },
              { key: 'snmp_v3', label: 'SNMP v3', count: typeCounts.snmp_v3 },
              { key: 'api', label: 'API', count: typeCounts.api },
            ]}
          />
          {hasFilters && <Button size="sm" variant="ghost" onClick={clearFilters}>Clear filters</Button>}
        </TableToolbar>

        <TableContainer
          attached
          fill
          /* footer prop, not a child — children scroll, the footer must not. */
          footer={
            <TableFooter
              left={loading ? 'Loading…' : `Showing ${filtered.length} of ${creds.length} profile${creds.length !== 1 ? 's' : ''}`}
            />
          }
        >
          {loading ? (
            <TableSkeleton rows={6} columns={5} />
          ) : loadError ? (
            <ErrorState
              title="Unable to load credentials"
              description="The credential vault could not be reached. Please retry."
              onRetry={load}
            />
          ) : (
            <table className="ui-table">
              <thead>
                <tr>
                  <th scope="col">Profile</th>
                  <th scope="col">Type</th>
                  <th scope="col">Username</th>
                  <th scope="col">Secret</th>
                  <th scope="col">Assigned assets</th>
                  <th className="ui-cell-actions" scope="col">Actions</th>
                </tr>
              </thead>
              <tbody>
                {filtered.length === 0 ? (
                  <tr>
                    <td colSpan={6} style={{ height: 'auto' }}>
                      {creds.length === 0 ? (
                        <EmptyState
                          icon={KeyRound}
                          title="No credential profiles yet"
                          description="Create a profile so the poller, discovery engine and SSH console can authenticate to your assets."
                          action={
                            <Button variant="primary" size="sm" icon={Plus} onClick={() => setShowModal(true)}>
                              Add credential
                            </Button>
                          }
                        />
                      ) : (
                        <EmptyState
                          icon={KeyRound}
                          title="No credentials match your filters"
                          description="No credential profiles match the current search or type filter."
                          action={<Button size="sm" onClick={clearFilters}>Clear filters</Button>}
                        />
                      )}
                    </td>
                  </tr>
                ) : filtered.map((c) => {
                  const assigned = assignments[c.id] || []
                  return (
                    <tr key={c.id}>
                      <td className="ui-cell-primary">{c.name}</td>
                      <td>
                        <span className="inline-flex flex-wrap items-center gap-1">
                          <Tag tone="accent">{TYPE_LABELS[c.type] || c.type}</Tag>
                          {c.type === 'snmp_v3' && c.security_level && (
                            <span className="ui-meta" title="Security level · authentication · privacy">
                              {c.security_level}
                              {c.auth_protocol && ` · ${c.auth_protocol}`}
                              {c.priv_protocol && ` · ${c.priv_protocol}`}
                            </span>
                          )}
                        </span>
                      </td>
                      <td className="ui-cell-mono"><Value>{c.username}</Value></td>
                      <td>
                        {/* Metadata only — the stored secret is never sent to the client. */}
                        <span
                          className="inline-flex items-center gap-1.5 text-[12px]"
                          style={{ color: 'var(--text-muted)' }}
                          title="Encrypted at rest and not retrievable"
                        >
                          <Lock size={12} aria-hidden="true" />
                          <span className="font-mono tracking-widest">••••••••</span>
                        </span>
                      </td>
                      <td>
                        {assigned.length === 0 ? (
                          <span style={{ color: 'var(--text-muted)' }}>Unassigned</span>
                        ) : (
                          <span className="flex items-center gap-1.5" title={assigned.join(', ')}>
                            <Server size={12} style={{ color: 'var(--text-muted)' }} aria-hidden="true" />
                            <span className="ui-num">{assigned.length}</span>
                            <span className="ui-meta truncate" style={{ maxWidth: 180 }}>
                              {assigned.slice(0, 2).join(', ')}{assigned.length > 2 ? '…' : ''}
                            </span>
                          </span>
                        )}
                      </td>
                      <td className="ui-cell-actions">
                        <span className="ui-row-action inline-flex">
                          <ActionMenu
                            label={`Actions for ${c.name}`}
                            items={[
                              ...(c.type === 'ssh' ? [{
                                label: 'Assign devices',
                                icon: Link2,
                                onSelect: () => openAssign(c),
                              }] : []),
                              {
                                label: 'Change history',
                                icon: History,
                                onSelect: () => setHistoryFor(c),
                              },
                              {
                                label: 'Delete credential',
                                icon: Trash2,
                                danger: true,
                                onSelect: () => setConfirmDelete(c),
                              },
                            ]}
                          />
                        </span>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        </TableContainer>
      </div>

      <Modal
        open={showModal}
        onClose={() => { setShowModal(false); setFormError('') }}
        title="Add credential profile"
        description="Secrets are encrypted before storage and cannot be read back."
        icon={KeyRound}
        footer={
          <>
            <Button variant="ghost" onClick={() => setShowModal(false)}>Cancel</Button>
            <Button variant="primary" onClick={handleAdd} loading={saving}>Create profile</Button>
          </>
        }
      >
        <form onSubmit={handleAdd} className="space-y-4">
          {formError && <Callout tone="danger">{formError}</Callout>}

          <TextField
            label="Profile name"
            required
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            placeholder="Core switch SNMP"
            help="A recognisable name — this is what you attach to devices."
          />

          <SelectField
            label="Credential type"
            required
            value={form.type}
            onChange={(e) => setForm({ ...form, type: e.target.value })}
          >
            <option value="ssh">SSH</option>
            <option value="snmp_v2c">SNMP v2c</option>
            <option value="snmp_v3">SNMP v3</option>
            <option value="vcenter">VMware vCenter / ESXi</option>
            <option value="prism">Nutanix Prism</option>
            <option value="xapi">Citrix Hypervisor (XAPI)</option>
            <option value="proxmox">Proxmox VE API token</option>
            <option value="winrm">Microsoft Hyper-V (WinRM)</option>
            <option value="cisco_eox">Cisco EoX API</option>
          </SelectField>

          {needsUser && (
            <>
              <TextField
                label={isEox ? 'Client ID' : isProxmox ? 'Token ID' : 'Username'}
                placeholder={isProxmox ? 'nms@pve!monitor' : isWinrm ? 'DOMAIN\\username or user@domain' : undefined}
                help={isProxmox ? 'user@realm!tokenname. Give the token the PVEAuditor role on / (read only).'
                  : isWinrm ? 'DOMAIN\\username or user@domain. Map this account to the NMS JEA endpoint on each Hyper-V host (read only).'
                  : undefined}
                value={form.username}
                onChange={(e) => setForm({ ...form, username: e.target.value })}
                autoComplete="off"
              />
              <PasswordField
                label={isEox ? 'Client secret' : isProxmox ? 'Token secret' : 'Password'}
                value={form.password}
                onChange={(e) => setForm({ ...form, password: e.target.value })}
                autoComplete="new-password"
              />
            </>
          )}

          {isV3 && (
            <>
              <TextField
                label="USM user name"
                required
                value={form.username}
                onChange={(e) => setForm({ ...form, username: e.target.value })}
                autoComplete="off"
              />
              <SelectField
                label="Security level"
                value={form.security_level}
                onChange={(e) => setForm({ ...form, security_level: e.target.value })}
              >
                {V3_LEVELS.map((l) => <option key={l.value} value={l.value}>{l.label}</option>)}
              </SelectField>
              {form.security_level !== 'noAuthNoPriv' && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <SelectField
                    label="Authentication protocol"
                    value={form.auth_protocol}
                    onChange={(e) => setForm({ ...form, auth_protocol: e.target.value })}
                  >
                    {AUTH_PROTOCOLS.map((p) => <option key={p} value={p}>{p}</option>)}
                  </SelectField>
                  <PasswordField
                    label="Authentication key"
                    value={form.password}
                    onChange={(e) => setForm({ ...form, password: e.target.value })}
                    autoComplete="new-password"
                    help="At least 8 characters."
                  />
                </div>
              )}
              {form.security_level === 'authPriv' && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <SelectField
                    label="Privacy protocol"
                    value={form.priv_protocol}
                    onChange={(e) => setForm({ ...form, priv_protocol: e.target.value })}
                    help="AES192C/AES256C use Cisco's key extension; the plain ones suit Net-SNMP and most others."
                  >
                    {PRIV_PROTOCOLS.map((p) => <option key={p} value={p}>{p}</option>)}
                  </SelectField>
                  <PasswordField
                    label="Privacy key"
                    value={form.priv_password}
                    onChange={(e) => setForm({ ...form, priv_password: e.target.value })}
                    autoComplete="new-password"
                    help="At least 8 characters."
                  />
                </div>
              )}
              <TextField
                label="Context name"
                value={form.context_name}
                onChange={(e) => setForm({ ...form, context_name: e.target.value })}
                autoComplete="off"
                help="Usually empty."
              />
            </>
          )}

          {needsCommunity && (
            <PasswordField
              label="Community string"
              value={form.community_string}
              onChange={(e) => setForm({ ...form, community_string: e.target.value })}
              autoComplete="off"
              help="Treated as a secret and encrypted like a password."
            />
          )}

          {form.type === 'ssh' && (
            <div>
              <label className="ui-label">Devices</label>
              <p className="ui-help mb-2 mt-0">
                Attach this profile so the SSH console can sign in without being
                asked for a password. You can change this later from the row menu.
              </p>
              <DeviceLinkPicker
                devices={devices}
                selectedIds={newDeviceIds}
                onChange={setNewDeviceIds}
              />
              {newConflicts.length > 0 && (
                <Callout tone="warning" className="mt-2">
                  {newConflicts.length} selected device{newConflicts.length !== 1 ? 's' : ''} already
                  {newConflicts.length !== 1 ? ' have' : ' has'} an SSH profile, which this will
                  replace: {newConflicts.map((x) => `${x.device} (${x.previous})`).join(', ')}.
                </Callout>
              )}
            </div>
          )}

          <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
        </form>
      </Modal>

      <Modal
        open={Boolean(assignFor)}
        onClose={() => { setAssignFor(null); setAssignError('') }}
        title="Assign devices"
        description={assignFor
          ? `Devices the SSH console and config backup should sign in to with “${assignFor.name}”.`
          : ''}
        size="lg"
        icon={Link2}
        footer={
          <>
            <Button variant="ghost" onClick={() => setAssignFor(null)} disabled={assignSaving}>
              Cancel
            </Button>
            <Button variant="primary" onClick={handleAssign} loading={assignSaving}>
              Save assignment
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          {assignError && <Callout tone="danger">{assignError}</Callout>}
          <DeviceLinkPicker
            devices={devices}
            selectedIds={assignIds}
            onChange={setAssignIds}
            credentialId={assignFor?.id ?? null}
            disabled={assignSaving}
          />
          {assignConflicts.length > 0 && (
            <Callout tone="warning">
              {assignConflicts.length} selected device{assignConflicts.length !== 1 ? 's' : ''} already
              {assignConflicts.length !== 1 ? ' have' : ' has'} a different SSH profile, which this
              will replace: {assignConflicts.map((x) => `${x.device} (${x.previous})`).join(', ')}.
            </Callout>
          )}
        </div>
      </Modal>

      <ObjectHistory
        open={Boolean(historyFor)}
        onClose={() => setHistoryFor(null)}
        objectType="credential"
        objectId={historyFor?.id}
        label={historyFor?.name}
      />

      <ConfirmDialog
        open={Boolean(confirmDelete)}
        onClose={() => setConfirmDelete(null)}
        onConfirm={handleDelete}
        loading={deleting}
        icon={Trash2}
        title="Delete credential profile"
        confirmLabel="Delete profile"
        message={
          confirmDelete
            ? `"${confirmDelete.name}" will be permanently deleted. Any device relying on it may stop polling until another profile is attached.`
            : ''
        }
      />
    </>
  )
}

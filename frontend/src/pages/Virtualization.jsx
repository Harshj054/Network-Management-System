import { useCallback, useEffect, useState } from 'react'
import { Boxes, Monitor, Pencil, PlugZap, Plus, RefreshCw, Server, Trash2 } from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import {
  Button, Card, CardHeader, Callout, ConfirmDialog, EmptyState, IconButton, MetricCard, Modal,
  SearchInput, SegmentedControl, SelectField, StatusBadge, Switch, Tag, TableSkeleton, TextField,
  friendlyError, useToast,
} from '../components/ui'
import { fmtRelative } from '../utils/format'
import VirtTree from '../components/virt/VirtTree'
import { DEFAULT_PORT_HELP, HYPERV_JEA_DEFAULT, PLATFORM_CREDENTIAL, PLATFORM_LABEL, pct } from '../components/virt/virt'

const POWER = [
  { key: '', label: 'All' }, { key: 'on', label: 'On' }, { key: 'off', label: 'Off' }, { key: 'suspended', label: 'Suspended' },
]
const BLANK = { name: '', platform: 'vmware', address: '', port: '', credential_id: '', verify_tls: true, enabled: true, interval_seconds: 300, options: {} }

function ConnectionModal({ open, initial, credentials, onClose, onSaved }) {
  const toast = useToast()
  const [form, setForm] = useState(initial || BLANK)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const wanted = PLATFORM_CREDENTIAL[form.platform]
  const options = credentials.filter((c) => c.type === wanted)

  const save = async () => {
    setSaving(true)
    setError(null)
    const body = {
      ...form, port: form.port ? Number(form.port) : null, credential_id: Number(form.credential_id),
      interval_seconds: Number(form.interval_seconds) || 300,
      // Only Hyper-V has options; other platforms must send none.
      options: form.platform === 'hyperv' ? { jea_endpoint: (form.options?.jea_endpoint || '').trim() } : {},
    }
    try {
      if (initial?.id) await api.put(`/virt/connections/${initial.id}`, body)
      else await api.post('/virt/connections', body)
      toast.success('Connection saved')
      onSaved()
    } catch (err) {
      setError(friendlyError(err, 'Could not save the connection'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal open={open} onClose={onClose} title={initial?.id ? 'Edit connection' : 'Add a hypervisor connection'}
      footer={(<><Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={saving} onClick={save}
          disabled={!form.name || !form.address || !form.credential_id}>Save</Button></>)}>
      <div className="space-y-3">
        {error && <Callout tone="danger">{error}</Callout>}
        <TextField label="Name" required value={form.name} onChange={(e) => set('name', e.target.value)} />
        <SelectField label="Platform" value={form.platform} disabled={Boolean(initial?.id)}
          onChange={(e) => {
            const p = e.target.value
            set('platform', p)
            set('credential_id', '')
            set('options', p === 'hyperv' ? { jea_endpoint: HYPERV_JEA_DEFAULT } : {})
          }}>
          {Object.entries(PLATFORM_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </SelectField>
        <div className="grid grid-cols-3 gap-3">
          <TextField className="col-span-2" label="Address" required
            help={form.platform === 'hyperv' ? 'The host or a cluster node, by the DNS name on its WinRM certificate' : 'Host name or IP, no https://'}
            value={form.address} onChange={(e) => set('address', e.target.value)} />
          <TextField label="Port" type="number" value={form.port} onChange={(e) => set('port', e.target.value)}
            help={DEFAULT_PORT_HELP[form.platform] || 'Default 443'} />
        </div>
        <SelectField label={`Credential (type ${wanted})`} required value={form.credential_id}
          onChange={(e) => set('credential_id', e.target.value)}
          help={options.length
            ? (form.platform === 'proxmox' ? 'An API token with the PVEAuditor role (read only).' : undefined)
            : `Create a ${wanted} credential on the Credentials page first.`}>
          <option value="">Choose…</option>
          {options.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </SelectField>
        {form.platform === 'hyperv' && (
          <TextField label="JEA endpoint (optional)" value={form.options?.jea_endpoint || ''}
            onChange={(e) => set('options', { ...(form.options || {}), jea_endpoint: e.target.value })}
            help="The restricted read-only PowerShell endpoint created by Install-NmsHyperVJea.ps1. Empty uses the default endpoint, which needs an administrator account." />
        )}
        <TextField label="Poll every (seconds)" type="number" min={60} max={86400} value={form.interval_seconds}
          onChange={(e) => set('interval_seconds', e.target.value)} />
        <Switch checked={form.verify_tls} onChange={(v) => set('verify_tls', v)}
          label={form.platform === 'kvm' ? 'Require a known SSH host key' : 'Verify the TLS certificate'} />
        <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />
      </div>
    </Modal>
  )
}

/** Hypervisors, clusters and VMs (Task 8.3). */
/* The virtual estate, shown as Inventory's Virtualization view (formerly its
   own page, /virtualization, which now redirects here). Connections are
   managed in a drawer opened from the toolbar. */
export default function Virtualization() {
  const { user } = useAuth()
  const toast = useToast()
  const isAdmin = user?.role === 'admin'
  const canPoll = ['admin', 'operator'].includes(user?.role) && !user?.restricted
  const [q, setQ] = useState('')
  const [power, setPower] = useState('')
  const [tree, setTree] = useState(null)
  const [summary, setSummary] = useState(null)
  const [conns, setConns] = useState([])
  const [creds, setCreds] = useState([])
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const [busy, setBusy] = useState(null)
  const [connsOpen, setConnsOpen] = useState(() => new URLSearchParams(window.location.search).get('connections') === '1')

  const load = useCallback(async () => {
    try {
      const [t, s, c] = await Promise.all([
        api.get('/virt/tree', { params: { q: q || undefined, power_state: power || undefined } }),
        api.get('/virt/summary'),
        api.get('/virt/connections'),
      ])
      setTree(t.data)
      setSummary(s.data)
      setConns(c.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Could not load the virtual estate'))
    }
  }, [q, power])
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (!isAdmin) return
    api.get('/credentials').then((r) => setCreds(r.data)).catch(() => {})
  }, [isAdmin])

  const act = async (c, what) => {
    setBusy(`${what}-${c.id}`)
    try {
      const r = await api.post(`/virt/connections/${c.id}/${what}`)
      if (r.data.ok === false) toast.error(`${c.name}: ${what === 'test' ? 'test' : 'poll'} failed`, r.data.error || '')
      else toast.success(`${c.name}: ${[r.data.clusters, r.data.hosts, r.data.vms].some((x) => x !== undefined)
        ? `${r.data.clusters ?? 0} clusters, ${r.data.hosts ?? 0} hosts, ${r.data.vms ?? 0} VMs` : 'OK'}`)
      if (what === 'poll') load()
    } catch (err) {
      toast.error(`Could not ${what} ${c.name}`, friendlyError(err))
    } finally {
      setBusy(null)
    }
  }

  const remove = async () => {
    try {
      await api.delete(`/virt/connections/${deleting.id}`)
      setDeleting(null)
      load()
    } catch (err) {
      toast.error('Could not delete the connection', friendlyError(err))
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <p className="ui-meta m-0 flex-1 min-w-[260px]">
          VMware vSphere, Nutanix Prism, Citrix Hypervisor, Linux KVM, Proxmox VE and Microsoft Hyper-V: clusters, hypervisor hosts, virtual machines and containers.
        </p>
        <Button icon={RefreshCw} onClick={load}>Refresh</Button>
        <Button icon={PlugZap} onClick={() => setConnsOpen(true)}>
          Connections <span className="ui-num ml-1">{conns.length}</span>
          {summary?.failing_connections > 0 && <Tag tone="danger" className="ml-1.5">{summary.failing_connections} failing</Tag>}
        </Button>
        {isAdmin && <Button variant="primary" icon={Plus} onClick={() => setEditing({})}>Add connection</Button>}
      </div>
      {error && <Callout tone="danger">{error}</Callout>}
      {summary && (
        <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))' }}>
          <MetricCard label="Connections" value={summary.connections} icon={PlugZap}
            sub={summary.failing_connections ? `${summary.failing_connections} failing` : 'all polling'} />
          <MetricCard label="Hosts" value={summary.hosts} icon={Server} />
          <MetricCard label="VMs" value={summary.vms} icon={Monitor} sub={`${summary.vms_on} on · ${summary.vms_off} off`} />
          {(summary.top_cpu || []).slice(0, 1).map((h) => (
            <MetricCard key={h.id} label="Busiest host (CPU)" value={pct(h.cpu_pct)} sub={h.name} icon={Boxes} />
          ))}
        </div>
      )}
      <Modal open={connsOpen} onClose={() => setConnsOpen(false)} placement="right" size="xl" title="Hypervisor connections"
             description="Where the virtual estate is read from: test, poll now, edit or remove a connection">
        {isAdmin && (
          <div className="flex justify-end mb-3">
            <Button variant="primary" icon={Plus} onClick={() => setEditing({})}>Add connection</Button>
          </div>
        )}
        {conns.length === 0 ? (
          <EmptyState icon={PlugZap} title="No hypervisor connections"
            description={isAdmin ? 'Add a vCenter/ESXi, Prism, XAPI, KVM (SSH), Proxmox VE or Hyper-V connection with a matching credential.' : 'An administrator has not added any yet.'} />
        ) : (
          <div className="overflow-x-auto mt-3">
            <table className="ui-table w-full">
              <thead><tr><th>Name</th><th>Platform</th><th>Address</th><th>Credential</th><th>Interval</th>
                <th>Last poll</th><th>Found</th><th /></tr></thead>
              <tbody>
                {conns.map((c) => (
                  <tr key={c.id}>
                    <td className="font-medium">{c.name}{!c.enabled && <Tag className="ml-2">disabled</Tag>}</td>
                    <td><Tag tone="accent">{PLATFORM_LABEL[c.platform] || c.platform}</Tag></td>
                    <td className="font-mono text-[12px]">{c.address}{c.port ? `:${c.port}` : ''}</td>
                    <td className="text-[12px]">{c.credential_name || '—'}</td>
                    <td className="ui-num">{Math.round(c.interval_seconds / 60)} min</td>
                    <td>
                      {c.last_poll_at ? (
                        <div className="flex items-center gap-2">
                          <StatusBadge status={c.last_ok ? 'ok' : 'failed'} />
                          <span className="ui-meta">{fmtRelative(c.last_poll_at)}</span>
                        </div>
                      ) : <span className="ui-meta">Never</span>}
                      {c.last_ok === false && c.last_error && <div className="ui-meta text-[11px]" style={{ color: 'var(--danger)' }}>{c.last_error}</div>}
                      {c.polling_paused && (
                        <div className="mt-1" title="Automatic polling stopped so a wrong password cannot lock the account">
                          <StatusBadge status="failed" label={`Paused after ${c.auth_failures} refused logins`} />
                          <div className="ui-meta text-[11px]">Fix the credential, then Test or Edit the connection to resume.</div>
                        </div>
                      )}
                    </td>
                    <td className="ui-meta text-[12px]">
                      {Object.keys(c.counts || {}).filter((k) => k !== 'auth_failures').length
                        ? Object.entries(c.counts).filter(([k]) => k !== 'auth_failures').map(([k, v]) => `${v} ${k}`).join(' · ')
                        : '—'}
                    </td>
                    <td className="text-right whitespace-nowrap">
                      {isAdmin && <Button size="sm" loading={busy === `test-${c.id}`} onClick={() => act(c, 'test')}>Test</Button>}
                      {canPoll && <Button size="sm" className="ml-1" loading={busy === `poll-${c.id}`} onClick={() => act(c, 'poll')}>Poll now</Button>}
                      {isAdmin && <IconButton icon={Pencil} label="Edit" onClick={() => setEditing(c)} />}
                      {isAdmin && <IconButton icon={Trash2} label="Delete" onClick={() => setDeleting(c)} />}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Modal>
      <Card className="p-5">
        <CardHeader
          title="Clusters, hosts and virtual machines"
          action={(
            <div className="flex items-center gap-2">
              <SegmentedControl items={POWER} value={power} onChange={setPower} ariaLabel="Power state" />
              <div style={{ width: 240 }}><SearchInput value={q} onChange={setQ} placeholder="VM, host or IP" /></div>
            </div>
          )}
        />
        <div className="mt-3">
          {!tree && !error && <TableSkeleton rows={5} />}
          {tree && tree.length === 0 && <EmptyState icon={Boxes} title="Nothing to show"
            description={isAdmin ? 'No virtual estate yet. Open Connections to add a hypervisor.' : 'No virtual estate is visible to this account yet.'} />}
          {tree && tree.length > 0 && <VirtTree connections={tree} />}
        </div>
      </Card>
      {editing && (
        <ConnectionModal open initial={editing.id ? { ...editing, port: editing.port || '' } : null}
          credentials={creds} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); load() }} />
      )}
      <ConfirmDialog open={Boolean(deleting)} onClose={() => setDeleting(null)} onConfirm={remove}
        title="Delete this connection?" confirmLabel="Delete"
        message={deleting ? `${deleting.name} and every cluster, host and VM read from it will be removed.` : ''} />
    </div>
  )
}

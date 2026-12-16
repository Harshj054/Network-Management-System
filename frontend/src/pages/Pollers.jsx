import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  AlertTriangle, ArrowRightLeft, Copy, Download, KeyRound, Pencil, Plus, RefreshCw, Server,
  ServerCog, ShieldOff, Split, Trash2, Unlock, Inbox,
} from 'lucide-react'
import api from '../api'
import { useAuth } from '../context/AuthContext'
import {
  Button, Card, CardHeader, Callout, ConfirmDialog, EmptyState, IconButton, MetricCard, Modal,
  SearchInput, SelectField, StatusBadge, StatusDot, Switch, Tag, TableSkeleton, TextField, Tooltip,
  friendlyError, useToast,
} from '../components/ui'
import { fmtDateTime, fmtRelative } from '../utils/format'

/* Remote, regional and OT-edge pollers (Tasks 10.1, 10.2). */

const ROLE_LABEL = { regional: 'Regional', remote: 'Remote', ot_edge: 'OT edge' }
const STATUS_LABEL = { healthy: 'Healthy', stale: 'Silent', never: 'Never seen', disabled: 'Disabled' }
const STATUS_TONE = { healthy: 'success', stale: 'danger', never: 'warning', disabled: 'neutral' }
const FAILOVER_LABEL = { parent: 'To upstream', node: 'To a named node', none: 'None (wait)' }
const SCOPE_LABEL = { device: 'Device', subnet: 'Subnet (CIDR)', group: 'Subnet group' }
const BLANK = {
  name: '', role: 'remote', parent_id: '', description: '', enabled: true, auth_mode: 'token', cert_cn: '',
  failover_mode: 'parent', failover_node_id: '', failover_after_seconds: 120, ot_transport: 'udp',
}

const apiBase = () => `${window.location.protocol}//${window.location.hostname}:5010`

function NodeStatus({ node }) {
  return (
    <div className="flex items-center gap-2">
      <StatusBadge tone={STATUS_TONE[node.status] || 'neutral'} label={STATUS_LABEL[node.status] || node.status} />
      {node.last_heartbeat_at && <span className="ui-meta">{fmtRelative(node.last_heartbeat_at)}</span>}
    </div>
  )
}

function OneWayBadge() {
  return (
    <Tooltip content="Data crosses a data diode one way. Nothing is ever acknowledged back to the OT side.">
      <Tag tone="warning"><ShieldOff size={11} className="inline mr-1" aria-hidden="true" />One-way · unacknowledged</Tag>
    </Tooltip>
  )
}

function CopyBox({ text, label }) {
  const toast = useToast()
  const copy = () => navigator.clipboard?.writeText(text).then(() => toast.success(`${label} copied`)).catch(() => {})
  return (
    <div className="flex items-start gap-2">
      <pre className="flex-1 font-mono text-[12px] p-2 rounded overflow-x-auto"
        style={{ background: 'var(--bg-hover)', whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{text}</pre>
      <IconButton icon={Copy} label={`Copy ${label}`} onClick={copy} />
    </div>
  )
}

/** Shown once after create / rotate: the token never comes back from the server. */
function TokenModal({ shown, onClose }) {
  if (!shown) return null
  const { node, token } = shown
  const ot = node.role === 'ot_edge'
  const steps = [
    'mkdir -p remote-poller',
    `echo -n '${token}' > remote-poller/token && chmod 600 remote-poller/token`,
    `POLLER_NODE=${node.name} POLLER_UPSTREAM_URL=${apiBase()} \\\n  docker compose -p nms_remote -f docker-compose.remote-poller.yml up -d`,
  ].join('\n')
  return (
    <Modal open onClose={onClose} size="lg" title={ot ? `OT edge ${node.name} created` : `Token for ${node.name}`}
      footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
      <div className="space-y-3">
        {ot ? (
          <>
            <Callout tone="info">
              An OT edge is configured offline. Export its signed bundle (row action “Download bundle”) and the
              central public key, carry both across to the OT host, then start it there.
            </Callout>
            <CopyBox label="steps" text={[
              '# on the OT host, next to docker-compose.ot-edge.yml',
              'mkdir -p ot-edge && cp <export>.bundle.json ot-edge/bundle.json && chmod 600 ot-edge/bundle.json',
              'cp central.pub ot-edge/central.pub',
              'docker compose -f docker-compose.ot-edge.yml up -d',
            ].join('\n')} />
          </>
        ) : (
          <>
            {token ? (
              <>
                <Callout tone="warning">
                  This token is shown once. Copy it now; only its hash is stored. Rotating it later stops the old one at once.
                </Callout>
                <CopyBox label="token" text={token} />
                <div className="ui-meta">On the site host (with docker-compose.remote-poller.yml from the NMS release):</div>
                <CopyBox label="commands" text={steps} />
                {node.role === 'regional' && (
                  <div className="ui-meta">
                    Regional node: also set POLLER_RELAY_PORT (and publish it) so child pollers can use this node as their upstream.
                  </div>
                )}
              </>
            ) : (
              <Callout tone="info">
                This node authenticates with a client certificate (CN {node.cert_cn}). Set POLLER_CLIENT_CERT and
                POLLER_CLIENT_KEY on the site host; the TLS proxy in front of the API must pass the verified CN.
              </Callout>
            )}
          </>
        )}
      </div>
    </Modal>
  )
}

function NodeModal({ initial, nodes, onClose, onSaved }) {
  const editing = Boolean(initial?.id)
  const [form, setForm] = useState(() => (editing ? {
    ...BLANK, ...initial, parent_id: initial.parent_id || '', failover_node_id: initial.failover_node_id || '',
    cert_cn: initial.cert_cn || '', description: initial.description || '', ot_transport: initial.ot_transport || 'udp',
  } : BLANK))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const ot = form.role === 'ot_edge'
  const regionals = nodes.filter((n) => n.role === 'regional' && n.id !== initial?.id)
  const targets = nodes.filter((n) => n.role !== 'ot_edge' && n.id !== initial?.id)

  const save = async () => {
    setSaving(true)
    setError(null)
    const body = {
      name: form.name, description: form.description || null, enabled: form.enabled,
      auth_mode: form.auth_mode, cert_cn: form.cert_cn || null,
      failover_mode: ot ? 'none' : form.failover_mode,
      failover_node_id: !ot && form.failover_mode === 'node' && form.failover_node_id ? Number(form.failover_node_id) : null,
      failover_after_seconds: Number(form.failover_after_seconds) || 120,
      parent_id: !ot && form.parent_id ? Number(form.parent_id) : null,
      ot_transport: ot ? form.ot_transport : null,
    }
    try {
      if (editing) {
        await api.put(`/pollers/nodes/${initial.id}`, body)
        onSaved(null)
      } else {
        const r = await api.post('/pollers/nodes', { ...body, role: form.role })
        onSaved(r.data)
      }
    } catch (err) {
      setError(friendlyError(err, 'Could not save the poller node'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal open onClose={onClose} size="lg" title={editing ? `Edit ${initial.name}` : 'Add a poller node'}
      description="No licence step: a node is configuration like any other."
      footer={(<><Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={saving} onClick={save}
          disabled={!form.name || (form.auth_mode !== 'token' && !form.cert_cn)
            || (form.failover_mode === 'node' && !ot && !form.failover_node_id)}>Save</Button></>)}>
      <div className="space-y-3">
        {error && <Callout tone="danger">{error}</Callout>}
        <div className="grid grid-cols-2 gap-3">
          <TextField label="Name" required value={form.name} help="Lower-case letters, digits and '-'"
            onChange={(e) => set('name', e.target.value)} />
          <SelectField label="Role" value={form.role} disabled={editing} onChange={(e) => set('role', e.target.value)}>
            {Object.entries(ROLE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </SelectField>
        </div>
        {ot ? (
          <>
            <Callout tone="info">
              OT edges sit behind a data diode: they report one way, are configured by a signed bundle carried across
              offline, and never fail over (nothing on this side can reach their devices).
            </Callout>
            <SelectField label="Diode transport" value={form.ot_transport} onChange={(e) => set('ot_transport', e.target.value)}>
              <option value="udp">UDP datagrams (sequence numbers + FEC)</option>
              <option value="file">File drop (diode replicates a folder)</option>
            </SelectField>
          </>
        ) : (
          <>
            <SelectField label="Upstream" value={form.parent_id} onChange={(e) => set('parent_id', e.target.value)}
              help="A remote node may report through a regional poller (multi-level); otherwise straight to central.">
              <option value="">Central server</option>
              {regionals.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}
            </SelectField>
            <div className="grid grid-cols-3 gap-3">
              <SelectField label="If this node goes silent" value={form.failover_mode}
                onChange={(e) => set('failover_mode', e.target.value)}>
                {Object.entries(FAILOVER_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </SelectField>
              {form.failover_mode === 'node' && (
                <SelectField label="Fail over to" required value={form.failover_node_id}
                  onChange={(e) => set('failover_node_id', e.target.value)}>
                  <option value="">Choose…</option>
                  {targets.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}
                </SelectField>
              )}
              <TextField label="Silent after (seconds)" type="number" min={60} max={86400}
                value={form.failover_after_seconds} onChange={(e) => set('failover_after_seconds', e.target.value)} />
            </div>
          </>
        )}
        <div className="grid grid-cols-2 gap-3">
          <SelectField label="Authentication" value={form.auth_mode} onChange={(e) => set('auth_mode', e.target.value)}>
            <option value="token">Token</option>
            <option value="mtls">Mutual TLS (client certificate)</option>
            <option value="both">Token or mutual TLS</option>
          </SelectField>
          {form.auth_mode !== 'token' && (
            <TextField label="Client certificate CN" required value={form.cert_cn}
              onChange={(e) => set('cert_cn', e.target.value)} />
          )}
        </div>
        <TextField label="Description" value={form.description} onChange={(e) => set('description', e.target.value)} />
        <Switch checked={form.enabled} onChange={(v) => set('enabled', v)} label="Enabled" />
      </div>
    </Modal>
  )
}

function BundleModal({ node, onClose }) {
  const toast = useToast()
  const [form, setForm] = useState({
    mode: node.ot_transport || 'udp', host: '', port: 5515, dir: '/ot/outbound', fec_k: 8,
    expires_days: '', syslog_port: '', rotate_key: false,
  })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const go = async () => {
    setBusy(true)
    setError(null)
    const transport = form.mode === 'udp'
      ? { mode: 'udp', host: form.host, port: Number(form.port) }
      : { mode: 'file', dir: form.dir }
    try {
      const r = await api.post(`/pollers/nodes/${node.id}/ot-bundle`, {
        transport, fec_k: Number(form.fec_k) || 8, rotate_key: form.rotate_key,
        expires_days: form.expires_days ? Number(form.expires_days) : null,
        syslog_port: form.syslog_port ? Number(form.syslog_port) : null,
      }, { responseType: 'blob' })
      const m = /filename="?([^";]+)"?/.exec(r.headers?.['content-disposition'] || '')
      const href = URL.createObjectURL(r.data)
      const a = document.createElement('a')
      a.href = href
      a.download = m ? m[1] : `ot-${node.name}.bundle.json`
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(href), 2000)
      toast.success('Bundle downloaded', 'It contains the stream key and SNMP communities: keep it private.')
      onClose(true)
    } catch (err) {
      let msg = friendlyError(err, 'Could not export the bundle')
      if (err?.response?.data instanceof Blob) {
        try { msg = JSON.parse(await err.response.data.text()).detail || msg } catch { /* keep msg */ }
      }
      setError(msg)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Modal open onClose={() => onClose(false)} size="lg" title={`Signed bundle for ${node.name}`}
      description="Each export gets a higher serial; the edge refuses older ones."
      footer={(<><Button onClick={() => onClose(false)}>Cancel</Button>
        <Button variant="primary" icon={Download} loading={busy} onClick={go}
          disabled={form.mode === 'udp' ? !form.host || !form.port : !form.dir}>Sign and download</Button></>)}>
      <div className="space-y-3">
        {error && <Callout tone="danger">{error}</Callout>}
        <SelectField label="Transport" value={form.mode} onChange={(e) => set('mode', e.target.value)}>
          <option value="udp">UDP datagrams</option>
          <option value="file">File drop</option>
        </SelectField>
        {form.mode === 'udp' ? (
          <div className="grid grid-cols-3 gap-3">
            <TextField className="col-span-2" label="Receiver address (as seen from the OT side)" required
              value={form.host} onChange={(e) => set('host', e.target.value)} help="Often the diode's input address" />
            <TextField label="UDP port" type="number" value={form.port} onChange={(e) => set('port', e.target.value)} />
          </div>
        ) : (
          <TextField label="Outbound folder on the edge" required value={form.dir}
            onChange={(e) => set('dir', e.target.value)} help="The folder the diode replicates to the central OT_DROP_DIR" />
        )}
        <div className="grid grid-cols-3 gap-3">
          <TextField label="FEC group size" type="number" min={1} max={64} value={form.fec_k}
            onChange={(e) => set('fec_k', e.target.value)} help="One parity packet per N; any single loss is rebuilt" />
          <TextField label="Expires after (days)" type="number" value={form.expires_days}
            onChange={(e) => set('expires_days', e.target.value)} help="Blank: never" />
          <TextField label="Forward syslog on UDP port" type="number" value={form.syslog_port}
            onChange={(e) => set('syslog_port', e.target.value)} help="Blank: off" />
        </div>
        <Switch checked={form.rotate_key} onChange={(v) => set('rotate_key', v)}
          label="Rotate the stream key (the running edge stops being accepted until it gets this bundle)" />
      </div>
    </Modal>
  )
}

function PublicKeyModal({ onClose }) {
  const [pem, setPem] = useState(null)
  const [error, setError] = useState(null)
  useEffect(() => {
    api.get('/pollers/ot/public-key', { responseType: 'text' })
      .then((r) => setPem(r.data)).catch((err) => setError(friendlyError(err, 'Could not read the key')))
  }, [])
  return (
    <Modal open onClose={onClose} size="lg" title="Central public key for OT edges"
      description="Pin it once on each OT edge as ot-edge/central.pub; bundles that do not verify against it are refused."
      footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
      {error && <Callout tone="danger">{error}</Callout>}
      {pem ? <CopyBox label="public key" text={pem} /> : !error && <TableSkeleton rows={3} />}
    </Modal>
  )
}

function Head({ title, subtitle, action }) {
  return (
    <>
      <CardHeader title={title} action={action} />
      {subtitle && <div className="ui-meta text-[12px] mt-1">{subtitle}</div>}
    </>
  )
}

function KV({ label, children }) {
  return (
    <div>
      <div className="ui-meta text-[11px]">{label}</div>
      <div className="text-[13px]">{children ?? '—'}</div>
    </div>
  )
}

function NodeDetail({ node, onClose }) {
  const [batches, setBatches] = useState(null)
  const [runs, setRuns] = useState(null)
  const [ot, setOt] = useState(null)
  const [gaps, setGaps] = useState(null)
  const isOt = node.role === 'ot_edge'
  useEffect(() => {
    api.get(`/pollers/nodes/${node.id}/batches`, { params: { limit: 30 } }).then((r) => setBatches(r.data)).catch(() => setBatches([]))
    api.get(`/pollers/nodes/${node.id}/runs`, { params: { limit: 20 } }).then((r) => setRuns(r.data)).catch(() => setRuns([]))
    if (isOt) {
      api.get(`/pollers/nodes/${node.id}/ot-status`).then((r) => setOt(r.data)).catch(() => setOt(null))
      api.get(`/pollers/nodes/${node.id}/ot-gaps`, { params: { include_recovered: true, limit: 50 } })
        .then((r) => setGaps(r.data)).catch(() => setGaps([]))
    }
  }, [node.id, isOt])
  const st = node.stats || {}
  const os = ot?.state || {}
  return (
    <Modal open onClose={onClose} size="xl" title={`${node.name} · ${ROLE_LABEL[node.role]}`}
      footer={<Button onClick={onClose}>Close</Button>}>
      <div className="space-y-4">
        <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' }}>
          <KV label="Status"><NodeStatus node={node} /></KV>
          <KV label="Transport">{isOt ? <OneWayBadge /> : 'HTTPS'}</KV>
          <KV label="Version">{node.version}</KV>
          <KV label="Address">{node.last_address}</KV>
          <KV label="Lease holder">{node.instance_id ? `${node.instance_id.slice(0, 12)}… until ${fmtDateTime(node.lease_expires_at)}` : null}</KV>
          <KV label="Last batch">{node.last_batch_at ? fmtRelative(node.last_batch_at) : null}</KV>
        </div>
        {isOt && ot && (
          <Card className="p-4">
            <Head title="Diode stream" />
            <Callout tone="warning" className="mt-2">No acknowledgements — one-way. Delivery is inferred from sequence numbers only.</Callout>
            <div className="grid gap-3 mt-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(140px, 1fr))' }}>
              <KV label="Epoch">{os.epoch ? String(os.epoch).slice(0, 16) : null}</KV>
              <KV label="Last sequence">{os.last_seq}</KV>
              <KV label="Received">{os.received}</KV>
              <KV label="Rebuilt by FEC">{os.fec_recovered}</KV>
              <KV label="Lost packets">{ot.lost_packets_total}</KV>
              <KV label="Gaps">{ot.gaps_total}</KV>
              <KV label="Bad HMAC (dropped)">{os.bad_hmac}</KV>
              <KV label="Last message">{ot.last_message_at ? fmtRelative(ot.last_message_at) : null}</KV>
              <KV label="Bundle serial">{ot.bundle_serial}</KV>
            </div>
            <div className="overflow-x-auto mt-3">
              <table className="ui-table w-full">
                <thead><tr><th>Sequences</th><th>From</th><th>To</th><th>Packets</th><th>Outcome</th></tr></thead>
                <tbody>
                  {(gaps || []).map((g) => (
                    <tr key={g.id}>
                      <td className="font-mono text-[12px]">{g.from_seq}–{g.to_seq}</td>
                      <td className="ui-meta">{fmtDateTime(g.from_at)}</td>
                      <td className="ui-meta">{fmtDateTime(g.to_at)}</td>
                      <td className="ui-num">{g.packets}</td>
                      <td>{g.recovered ? <Tag tone="success">Rebuilt (FEC)</Tag>
                        : <Tooltip content="Counted as unobserved (unknown), never as device down"><Tag tone="danger">Lost</Tag></Tooltip>}</td>
                    </tr>
                  ))}
                  {gaps && gaps.length === 0 && <tr><td colSpan={5} className="ui-meta">No gaps recorded.</td></tr>}
                </tbody>
              </table>
            </div>
          </Card>
        )}
        {!isOt && (
          <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' }}>
            <KV label="Buffered">{`${st.buffered_items ?? 0} items in ${st.buffered_batches ?? 0} batches`}</KV>
            <KV label="Oldest buffered">{st.oldest_buffered_seconds ? `${Math.round(st.oldest_buffered_seconds / 60)} min` : null}</KV>
            <KV label="Dropped (buffer full)">{st.dropped_batches ? `${st.dropped_items} items / ${st.dropped_batches} batches` : 'none'}</KV>
            <KV label="Upstream link">{st.upstream_ok === false ? st.last_upstream_error || 'down' : st.upstream_ok ? 'OK' : null}</KV>
            <KV label="Jobs / devices">{st.jobs != null ? `${st.jobs} / ${st.devices}` : null}</KV>
            <KV label="Lease conflicts">{st.lease_conflicts || 0}</KV>
          </div>
        )}
        <Card className="p-4">
          <Head title="Recent batches" />
          <div className="overflow-x-auto mt-2">
            <table className="ui-table w-full">
              <thead><tr><th>Received</th><th>Batch</th><th>Via</th><th>Items</th><th>Applied</th><th>Rejected</th><th>Error</th></tr></thead>
              <tbody>
                {(batches || []).map((b) => (
                  <tr key={b.id}>
                    <td className="ui-meta">{fmtDateTime(b.received_at)}</td>
                    <td className="font-mono text-[11px]">{b.batch_id.slice(0, 20)}</td>
                    <td className="text-[12px]">{b.via || (b.source === 'diode' ? 'diode' : 'direct')}</td>
                    <td className="ui-num">{b.items}</td>
                    <td>{b.processed_at ? <span className="ui-meta">{fmtRelative(b.processed_at)}</span> : <Tag tone="warning">Queued</Tag>}</td>
                    <td className="ui-num">{b.rejected ? <Tag tone="danger">{b.rejected}</Tag> : 0}</td>
                    <td className="text-[11px]" style={{ color: 'var(--danger)' }}>{b.error}</td>
                  </tr>
                ))}
                {batches && batches.length === 0 && <tr><td colSpan={7} className="ui-meta">Nothing received yet.</td></tr>}
              </tbody>
            </table>
          </div>
        </Card>
        <Card className="p-4">
          <Head title="Observation windows" subtitle="Time this node was watching; availability counts nothing outside them." />
          <div className="overflow-x-auto mt-2">
            <table className="ui-table w-full">
              <thead><tr><th>Run</th><th>Started</th><th>Last seen</th></tr></thead>
              <tbody>
                {(runs || []).map((r) => (
                  <tr key={r.run_key}>
                    <td className="font-mono text-[11px]">{r.run_key}</td>
                    <td className="ui-meta">{fmtDateTime(r.started_at)}</td>
                    <td className="ui-meta">{fmtDateTime(r.last_seen_at)}</td>
                  </tr>
                ))}
                {runs && runs.length === 0 && <tr><td colSpan={3} className="ui-meta">None yet.</td></tr>}
              </tbody>
            </table>
          </div>
        </Card>
        {!isOt && Object.keys(st).length > 0 && (
          <details>
            <summary className="ui-meta cursor-pointer">All reported statistics</summary>
            <pre className="font-mono text-[11px] p-2 rounded mt-2 overflow-x-auto" style={{ background: 'var(--bg-hover)' }}>
              {JSON.stringify(st, null, 2)}
            </pre>
          </details>
        )}
      </div>
    </Modal>
  )
}

function Tree({ node, statusOf }) {
  return (
    <ul className="pl-4" style={{ borderLeft: '1px solid var(--border)' }}>
      {node.children.map((c) => (
        <li key={c.id} className="py-1">
          <div className="flex items-center gap-2">
            <StatusDot status={statusOf(c.id) === 'healthy' ? 'up' : statusOf(c.id) === 'stale' ? 'down' : 'unknown'} />
            <span className="font-medium">{c.name}</span>
            <span className="ui-meta">{STATUS_LABEL[statusOf(c.id)]}</span>
          </div>
          {c.children.length > 0 && <Tree node={c} statusOf={statusOf} />}
        </li>
      ))}
    </ul>
  )
}

/** Search devices through the placement API (which already knows zone and owner). */
function useDeviceSearch(q) {
  const [items, setItems] = useState([])
  useEffect(() => {
    if (!q || q.length < 2) return undefined
    const t = setTimeout(() => {
      api.get('/pollers/devices', { params: { q, limit: 20 } }).then((r) => setItems(r.data.items)).catch(() => setItems([]))
    }, 250)
    return () => clearTimeout(t)
  }, [q])
  return q && q.length >= 2 ? items : []
}

function AssignmentModal({ initial, nodes, groups, onClose, onSaved }) {
  const [form, setForm] = useState(initial?.id ? { ...initial } : {
    node_id: nodes[0]?.id || '', scope_type: 'subnet', scope_value: '', priority: 100,
  })
  const [devQ, setDevQ] = useState('')
  const found = useDeviceSearch(devQ)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(null)
  const set = (k, v) => setForm((f) => ({ ...f, [k]: v }))
  const save = async () => {
    setSaving(true)
    setError(null)
    const body = { ...form, node_id: Number(form.node_id), priority: Number(form.priority) || 100, scope_value: String(form.scope_value) }
    try {
      if (initial?.id) await api.put(`/pollers/assignments/${initial.id}`, body)
      else await api.post('/pollers/assignments', body)
      onSaved()
    } catch (err) {
      setError(friendlyError(err, 'Could not save the assignment'))
    } finally {
      setSaving(false)
    }
  }
  return (
    <Modal open onClose={onClose} title={initial?.id ? 'Edit assignment' : 'Assign devices to a poller'}
      description="A device rule beats a subnet rule (longest prefix first), which beats a group rule. Unassigned devices stay with central."
      footer={(<><Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={saving} onClick={save} disabled={!form.node_id || !form.scope_value}>Save</Button></>)}>
      <div className="space-y-3">
        {error && <Callout tone="danger">{error}</Callout>}
        <SelectField label="Poller" required value={form.node_id} onChange={(e) => set('node_id', e.target.value)}>
          {nodes.map((n) => <option key={n.id} value={n.id}>{n.name} ({ROLE_LABEL[n.role]})</option>)}
        </SelectField>
        <div className="grid grid-cols-3 gap-3">
          <SelectField className="col-span-2" label="Scope" value={form.scope_type}
            onChange={(e) => { set('scope_type', e.target.value); set('scope_value', '') }}>
            {Object.entries(SCOPE_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </SelectField>
          <TextField label="Priority" type="number" value={form.priority} help="Lower wins a tie"
            onChange={(e) => set('priority', e.target.value)} />
        </div>
        {form.scope_type === 'subnet' && (
          <TextField label="Subnet" required placeholder="10.60.0.0/24" value={form.scope_value}
            onChange={(e) => set('scope_value', e.target.value)} />
        )}
        {form.scope_type === 'group' && (
          <SelectField label="Subnet group" required value={form.scope_value} onChange={(e) => set('scope_value', e.target.value)}>
            <option value="">Choose…</option>
            {groups.map((g) => <option key={g.id} value={String(g.id)}>{g.name}</option>)}
          </SelectField>
        )}
        {form.scope_type === 'device' && (
          <div className="space-y-2">
            <SearchInput value={devQ} onChange={setDevQ} placeholder="Find a device by name or IP" />
            {form.scope_value && <div className="ui-meta">Selected device id {form.scope_value}</div>}
            {found.length > 0 && (
              <div className="rounded" style={{ border: '1px solid var(--border)', maxHeight: 200, overflowY: 'auto' }}>
                {found.map((d) => (
                  <button key={d.id} type="button" className="w-full text-left px-2 py-1 text-[13px]"
                    style={{ background: String(d.id) === String(form.scope_value) ? 'var(--accent-dim)' : undefined }}
                    onClick={() => set('scope_value', String(d.id))}>
                    {d.name} <span className="ui-meta font-mono">{d.ip_address}</span>
                    {d.zone === 'ot' && <Tag tone="warning" className="ml-2">OT</Tag>}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </Modal>
  )
}

function Placement({ nodes, isAdmin, onChanged }) {
  const toast = useToast()
  const [node, setNode] = useState('')
  const [state, setState] = useState('')
  const [q, setQ] = useState('')
  const [data, setData] = useState(null)
  const [selected, setSelected] = useState(() => new Set())
  const load = useCallback(() => {
    api.get('/pollers/devices', { params: { node: node || undefined, state: state || undefined, q: q || undefined, limit: 500 } })
      .then((r) => { setData(r.data); setSelected(new Set()) }).catch(() => setData({ total: 0, items: [] }))
  }, [node, state, q])
  useEffect(() => { load() }, [load])
  const toggle = (id) => setSelected((s) => {
    const n = new Set(s)
    if (n.has(id)) n.delete(id)
    else n.add(id)
    return n
  })
  const setZone = async (zone) => {
    try {
      const r = await api.put('/pollers/ot/zone', { device_ids: [...selected], zone })
      toast.success(zone ? `Marked ${r.data.changed} device(s) as OT` : `Cleared OT zone on ${r.data.changed} device(s)`,
        zone ? 'OT devices are polled only by an OT edge assigned to them.' : '')
      load()
      onChanged()
    } catch (err) {
      toast.error('Could not change the zone', friendlyError(err))
    }
  }
  return (
    <Card className="p-5">
      <Head title="Device placement" subtitle="Which poller owns each device and which one is polling it now."
        action={(
          <div className="flex items-center gap-2 flex-wrap">
            <select className="ui-select" value={node} onChange={(e) => setNode(e.target.value)} aria-label="Poller">
              <option value="">All pollers</option>
              <option value="central">Central</option>
              {nodes.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}
            </select>
            <select className="ui-select" value={state} onChange={(e) => setState(e.target.value)} aria-label="State">
              <option value="">Any state</option>
              <option value="remote">Owned by a remote poller</option>
              <option value="failed_over">Failed over</option>
              <option value="unpolled">Not polled</option>
              <option value="ot_unassigned">OT without an edge</option>
            </select>
            <div style={{ width: 220 }}><SearchInput value={q} onChange={setQ} placeholder="Name or IP" /></div>
          </div>
        )} />
      {isAdmin && selected.size > 0 && (
        <div className="flex items-center gap-2 mt-3">
          <span className="ui-meta">{selected.size} selected</span>
          <Button size="sm" icon={ShieldOff} onClick={() => setZone('ot')}>Mark as OT (behind diode)</Button>
          <Button size="sm" onClick={() => setZone(null)}>Clear OT zone</Button>
        </div>
      )}
      {!data ? <TableSkeleton rows={5} /> : data.items.length === 0 ? (
        <EmptyState icon={Server} title="No devices match" />
      ) : (
        <div className="overflow-x-auto mt-3">
          <table className="ui-table w-full">
            <thead><tr>{isAdmin && <th />}<th>Device</th><th>IP</th><th>Zone</th><th>Owner</th><th>Polling now</th><th>Rule</th></tr></thead>
            <tbody>
              {data.items.map((d) => (
                <tr key={d.id}>
                  {isAdmin && <td><input type="checkbox" checked={selected.has(d.id)} onChange={() => toggle(d.id)} aria-label={`Select ${d.name}`} /></td>}
                  <td><a href={`/inventory/${d.id}`} className="font-medium">{d.name}</a></td>
                  <td className="font-mono text-[12px]">{d.ip_address}</td>
                  <td>{d.zone === 'ot' ? <Tag tone="warning">OT · one-way</Tag> : <span className="ui-meta">IT</span>}</td>
                  <td>{d.owner || '—'}</td>
                  <td>
                    {d.polled ? d.effective : <Tag tone="danger">Not polled</Tag>}
                    {d.failed_over && d.polled && <Tag tone="warning" className="ml-2"><ArrowRightLeft size={11} className="inline mr-1" />Failed over</Tag>}
                  </td>
                  <td className="ui-meta">{d.reason === 'ot-unassigned' ? 'OT, no edge assigned' : d.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {data.total > data.items.length && <div className="ui-meta mt-2">Showing {data.items.length} of {data.total}.</div>}
        </div>
      )}
    </Card>
  )
}

/* Remote pollers and device placement, shown as two tabs of the Polling page
   (formerly the Pollers page, /pollers). */
export default function Pollers({ view = 'remote' }) {
  const { user } = useAuth()
  const toast = useToast()
  const isAdmin = user?.role === 'admin'
  const [ov, setOv] = useState(null)
  const [assignments, setAssignments] = useState([])
  const [groups, setGroups] = useState([])
  const [error, setError] = useState(null)
  const [editing, setEditing] = useState(null)
  const [shown, setShown] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const [detail, setDetail] = useState(null)
  const [bundleFor, setBundleFor] = useState(null)
  const [showKey, setShowKey] = useState(false)
  const [editAssign, setEditAssign] = useState(null)
  const [deletingAssign, setDeletingAssign] = useState(null)

  const load = useCallback(async () => {
    try {
      const [o, a] = await Promise.all([api.get('/pollers/overview'), api.get('/pollers/assignments')])
      setOv(o.data)
      setAssignments(a.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Could not load the pollers'))
    }
  }, [])
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (!isAdmin) return
    api.get('/subnet-groups').then((r) => setGroups(r.data || [])).catch(() => {})
  }, [isAdmin])

  const nodes = useMemo(() => ov?.nodes || [], [ov])
  const byId = useMemo(() => Object.fromEntries(nodes.map((n) => [n.id, n])), [nodes])
  const otEdges = nodes.filter((n) => n.role === 'ot_edge')
  const t = ov?.totals || {}

  const act = async (n, what) => {
    try {
      if (what === 'rotate') {
        const r = await api.post(`/pollers/nodes/${n.id}/rotate-token`)
        setShown({ node: n, token: r.data.token })
      } else if (what === 'release') {
        const r = await api.post(`/pollers/nodes/${n.id}/release-lease`)
        toast.success(r.data.released ? 'Lease released' : 'No lease was held', 'The next instance to heartbeat takes the node.')
      }
      load()
    } catch (err) {
      toast.error('Action failed', friendlyError(err))
    }
  }
  const removeNode = async () => {
    try {
      await api.delete(`/pollers/nodes/${deleting.id}`)
      setDeleting(null)
      load()
    } catch (err) {
      toast.error('Could not delete the node', friendlyError(err))
    }
  }
  const removeAssign = async () => {
    try {
      await api.delete(`/pollers/assignments/${deletingAssign.id}`)
      setDeletingAssign(null)
      load()
    } catch (err) {
      toast.error('Could not delete the assignment', friendlyError(err))
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <p className="ui-meta m-0 flex-1 min-w-[260px]">
          Remote and regional pollers (central ← regional ← remote) and OT edges behind data diodes. No per-poller licence.
        </p>
        <Button icon={RefreshCw} onClick={load}>Refresh</Button>
        {isAdmin && view === 'remote' && <Button icon={KeyRound} onClick={() => setShowKey(true)}>OT public key</Button>}
        {isAdmin && view === 'remote' && <Button variant="primary" icon={Plus} onClick={() => setEditing({})}>Add poller</Button>}
      </div>
      {error && <Callout tone="danger">{error}</Callout>}
      {ov && view === 'remote' && (
        <div className="grid gap-3" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))' }}>
          <MetricCard label="Central poller" value={STATUS_LABEL[ov.central.status] || ov.central.status} icon={ServerCog}
            sub={`${ov.central.devices_polling ?? 0} devices${ov.central.last_heartbeat_at ? ` · ${fmtRelative(ov.central.last_heartbeat_at)}` : ''}`} />
          <MetricCard label="Remote-owned devices" value={t.remote ?? 0} icon={Split} sub={`of ${t.devices ?? 0}`} />
          <MetricCard label="Failed over" value={t.failed_over ?? 0} icon={ArrowRightLeft} />
          <MetricCard label="Not polled" value={t.unpolled ?? 0} icon={AlertTriangle} />
          <MetricCard label="OT without an edge" value={t.ot_unassigned ?? 0} icon={ShieldOff} />
          <MetricCard label="Batches queued" value={t.pending_batches ?? 0} icon={Inbox} />
        </div>
      )}
      {/* Remote pollers: the nodes, then the assignments that route devices to them. */}
      {view === 'remote' && (
        <>
          {ov && (
            <div className="grid gap-4" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))' }}>
              <Card className="p-5">
                <Head title="Topology" subtitle="Who reports through whom" />
                <div className="mt-3">
                  <div className="flex items-center gap-2">
                    <StatusDot status={ov.central.status === 'healthy' ? 'up' : 'down'} />
                    <span className="font-medium">central</span>
                  </div>
                  {ov.tree.children.length ? <Tree node={ov.tree} statusOf={(id) => byId[id]?.status} />
                    : <div className="ui-meta mt-1">No remote pollers yet: the central poller polls everything.</div>}
                </div>
              </Card>
              <Card className="p-5">
                <Head title="OT edges" subtitle="Behind data diodes" />
                <div className="mt-3 space-y-2">
                  {otEdges.length === 0 && <div className="ui-meta">None.</div>}
                  {otEdges.map((n) => (
                    <div key={n.id} className="flex items-center gap-2 flex-wrap">
                      <StatusDot status={n.status === 'healthy' ? 'up' : n.status === 'stale' ? 'down' : 'unknown'} />
                      <button type="button" className="font-medium" onClick={() => setDetail(n)}>{n.name}</button>
                      <OneWayBadge />
                      <span className="ui-meta">{n.last_heartbeat_at ? `last data ${fmtRelative(n.last_heartbeat_at)}` : 'no data yet'}</span>
                    </div>
                  ))}
                </div>
              </Card>
            </div>
          )}
          <Card className="p-5">
            <Head title="Poller nodes" />
            {!ov ? <TableSkeleton rows={4} /> : nodes.length === 0 ? (
              <EmptyState icon={ServerCog} title="No poller nodes"
                description={isAdmin ? 'Add a remote poller per site or region, then assign devices to it by subnet, group or device.' : 'An administrator has not added any yet.'} />
            ) : (
              <div className="overflow-x-auto mt-3">
                <table className="ui-table w-full">
                  <thead><tr><th>Name</th><th>Role</th><th>Upstream</th><th>Status</th><th>Devices</th>
                    <th>Buffer</th><th>Link</th><th>Version</th><th>Failover</th><th /></tr></thead>
                  <tbody>
                    {nodes.map((n) => {
                      const st = n.stats || {}
                      const isOt = n.role === 'ot_edge'
                      return (
                        <tr key={n.id}>
                          <td>
                            <button type="button" className="font-medium" onClick={() => setDetail(n)}>{n.name}</button>
                            {n.description && <div className="ui-meta text-[11px]">{n.description}</div>}
                          </td>
                          <td>{isOt ? <OneWayBadge /> : <Tag tone="accent">{ROLE_LABEL[n.role]}</Tag>}</td>
                          <td>{isOt ? <span className="ui-meta">diode → central</span> : n.parent}</td>
                          <td><NodeStatus node={n} /></td>
                          <td className="ui-num">
                            <Tooltip content="Polling now / owned by assignment rules">
                              <span>{n.devices_polling} / {n.devices_owned}</span>
                            </Tooltip>
                          </td>
                          <td className="text-[12px]">
                            {isOt ? <span className="ui-meta">{n.ot_state?.received ?? 0} msgs</span> : (
                              <>
                                {st.buffered_items ? `${st.buffered_items} items` : <span className="ui-meta">empty</span>}
                                {st.dropped_batches > 0 && (
                                  <Tooltip content={`${st.dropped_items} items dropped when the buffer was full`}>
                                    <Tag tone="danger" className="ml-1">dropped</Tag>
                                  </Tooltip>
                                )}
                                {n.pending_batches > 0 && <div className="ui-meta text-[11px]">{n.pending_batches} queued centrally</div>}
                              </>
                            )}
                          </td>
                          <td className="text-[12px]">
                            {isOt ? <span className="ui-meta">no return path</span>
                              : st.upstream_ok === false ? <Tooltip content={st.last_upstream_error || ''}><Tag tone="danger">Upstream down</Tag></Tooltip>
                                : st.upstream_ok ? <Tag tone="success">OK</Tag> : <span className="ui-meta">—</span>}
                            {st.lease_conflicts > 0 && <Tooltip content="Another instance tried to take this node"><Tag tone="warning" className="ml-1">lease conflict</Tag></Tooltip>}
                          </td>
                          <td className="ui-meta">{n.version || '—'}</td>
                          <td className="text-[12px]">
                            {isOt ? <span className="ui-meta">never</span>
                              : n.failover_mode === 'node' ? `→ ${n.failover_node || '?'}` : FAILOVER_LABEL[n.failover_mode]}
                          </td>
                          <td className="text-right whitespace-nowrap">
                            {isAdmin && isOt && <IconButton icon={Download} label="Download bundle" onClick={() => setBundleFor(n)} />}
                            {isAdmin && n.auth_mode !== 'mtls' && <IconButton icon={KeyRound} label="Rotate token" onClick={() => act(n, 'rotate')} />}
                            {isAdmin && !isOt && n.instance_id && <IconButton icon={Unlock} label="Release lease" onClick={() => act(n, 'release')} />}
                            {isAdmin && <IconButton icon={Pencil} label="Edit" onClick={() => setEditing(n)} />}
                            {isAdmin && <IconButton icon={Trash2} label="Delete" onClick={() => setDeleting(n)} />}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </>
      )}
      {view === 'remote' && (
        <Card className="p-5" id="assignments">
          <Head title="Assignments"
            subtitle="Device rule › longest subnet › group. Lower priority wins a tie. Everything else stays with central."
            action={isAdmin && nodes.length > 0 && <Button size="sm" icon={Plus} onClick={() => setEditAssign({})}>Add</Button>} />
          {assignments.length === 0 ? (
            <EmptyState icon={Split} title="No assignments" description="Every device is polled by the central server." />
          ) : (
            <div className="overflow-x-auto mt-3">
              <table className="ui-table w-full">
                <thead><tr><th>Scope</th><th>Value</th><th>Poller</th><th>Priority</th><th /></tr></thead>
                <tbody>
                  {assignments.map((a) => (
                    <tr key={a.id}>
                      <td>{SCOPE_LABEL[a.scope_type]}</td>
                      <td className="font-mono text-[12px]">
                        {a.scope_type === 'group' ? (groups.find((g) => String(g.id) === a.scope_value)?.name || `group ${a.scope_value}`)
                          : a.scope_type === 'device' ? <a href={`/inventory/${a.scope_value}`}>device {a.scope_value}</a> : a.scope_value}
                      </td>
                      <td>{a.node}{byId[a.node_id]?.role === 'ot_edge' && <Tag tone="warning" className="ml-2">OT</Tag>}</td>
                      <td className="ui-num">{a.priority}</td>
                      <td className="text-right whitespace-nowrap">
                        {isAdmin && <IconButton icon={Pencil} label="Edit" onClick={() => setEditAssign(a)} />}
                        {isAdmin && <IconButton icon={Trash2} label="Delete" onClick={() => setDeletingAssign(a)} />}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}
      {view === 'placement' && <Placement nodes={nodes} isAdmin={isAdmin} onChanged={load} />}

      {editing && (
        <NodeModal initial={editing.id ? editing : null} nodes={nodes} onClose={() => setEditing(null)}
          onSaved={(created) => {
            setEditing(null)
            if (created) setShown(created)
            else toast.success('Poller node saved')
            load()
          }} />
      )}
      <TokenModal shown={shown} onClose={() => setShown(null)} />
      {detail && <NodeDetail node={detail} onClose={() => setDetail(null)} />}
      {bundleFor && <BundleModal node={bundleFor} onClose={(ok) => { setBundleFor(null); if (ok) load() }} />}
      {showKey && <PublicKeyModal onClose={() => setShowKey(false)} />}
      {editAssign && (
        <AssignmentModal initial={editAssign.id ? editAssign : null} nodes={nodes} groups={groups}
          onClose={() => setEditAssign(null)} onSaved={() => { setEditAssign(null); load() }} />
      )}
      <ConfirmDialog open={Boolean(deleting)} onClose={() => setDeleting(null)} onConfirm={removeNode}
        title="Delete this poller node?" confirmLabel="Delete"
        message={deleting ? `${deleting.name}, its assignments and its queued batches are removed; its devices return to the central poller (or stay unpolled if they are OT devices).` : ''} />
      <ConfirmDialog open={Boolean(deletingAssign)} onClose={() => setDeletingAssign(null)} onConfirm={removeAssign}
        title="Delete this assignment?" confirmLabel="Delete"
        message="The matching devices go back to the next rule, or to the central poller." />
    </div>
  )
}

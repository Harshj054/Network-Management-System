import { useState } from 'react'
import { Download, Terminal, MonitorDown, FileCode2 } from 'lucide-react'
import api from '../../api'
import { Button, Modal, TextField, Checkbox, useToast, friendlyError } from '../ui'

/**
 * Download dialog for the end-device setup scripts.
 *
 * These run on the device being monitored, not here. The server fills the
 * manager address and community into the script it serves, so the operator
 * can run it with no arguments; the generic file on disk still refuses to
 * run without them.
 *
 * A dialog rather than a dashboard card on purpose. The overview grid is
 * height-constrained (`lg:flex-1 lg:min-h-0` over `lg:grid-cols-3`), so a
 * fourth tile wraps to a second implicit row and the row above collapses to
 * its header strips. This is also a per-device task an operator does once,
 * not telemetry worth standing watch over.
 *
 * Downloads go through axios rather than a plain <a href> because the
 * endpoint is authenticated and a browser navigation would not carry the
 * bearer token.
 */

const TARGETS = [
  {
    key: 'linux',
    icon: Terminal,
    name: 'Linux',
    file: 'nms-agent-setup.sh',
    run: 'sudo ./nms-agent-setup.sh',
  },
  {
    key: 'windows',
    icon: MonitorDown,
    name: 'Windows',
    file: 'nms-agent-setup.bat',
    run: 'nms-agent-setup.bat  (as Administrator)',
  },
]

/* The browser is already talking to the NMS, so its own hostname is the
   right default when it is an address rather than a name. */
function guessManager() {
  const h = window.location.hostname
  return /^\d{1,3}(\.\d{1,3}){3}$/.test(h) ? h : ''
}

export default function AgentSetupPanel({ open, onClose }) {
  const toast = useToast()
  const [manager, setManager] = useState(guessManager)
  const [community, setCommunity] = useState('')
  const [syslog, setSyslog] = useState(false)
  const [busy, setBusy] = useState(null)
  const [touched, setTouched] = useState(false)

  /* Trimmed here rather than in onChange: rewriting the value mid-keystroke
     moves the caret and stops a space from ever being typed. */
  const mgr = manager.trim()
  const comm = community.trim()
  const managerValid = /^\d{1,3}(\.\d{1,3}){3}$/.test(mgr)
    && mgr.split('.').every((o) => Number(o) <= 255)
  const communityValid = /^[A-Za-z0-9_.@-]{1,64}$/.test(comm)
  const ready = managerValid && communityValid

  const download = async (target) => {
    setTouched(true)
    if (!ready) return
    setBusy(target.key)
    try {
      const res = await api.get(`/agent-scripts/${target.key}`, {
        params: { manager: mgr, community: comm, syslog },
        responseType: 'blob',
      })
      const url = URL.createObjectURL(res.data)
      const a = document.createElement('a')
      a.href = url
      a.download = target.file
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      toast.success(`${target.file} downloaded`, `Run it on the device: ${target.run}`)
    } catch (err) {
      toast.error(`Could not download the ${target.name} script`, friendlyError(err))
    } finally {
      setBusy(null)
    }
  }

  return (
    <Modal
      open={open}
      onClose={onClose}
      size="lg"
      icon={FileCode2}
      title="Device setup scripts"
      description="Run on the device you want to monitor. Installs the SNMP agent, allows this server only, opens the firewall and enables the MIBs NetOrbit polls."
    >
      <div className="flex flex-col gap-4">
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <TextField
          label="NetOrbit server address"
          value={manager}
          onChange={(e) => setManager(e.target.value)}
          placeholder="192.168.2.190"
          error={touched && !managerValid ? 'Enter a valid IPv4 address' : undefined}
          help="Baked into the script as the only permitted poller"
        />
        <TextField
          label="SNMP community"
          value={community}
          onChange={(e) => setCommunity(e.target.value)}
          placeholder="choose-a-string"
          error={touched && !communityValid
            ? 'Letters, digits and _ . @ - only (max 64)'
            : undefined}
          help="Must match a credential configured here"
        />
      </div>

      <Checkbox
        label="Also forward syslog to this server"
        description="rsyslog on Linux; a scheduled PowerShell forwarder on Windows (UDP 514)"
        checked={syslog}
        onChange={(e) => setSyslog(e.target.checked)}
      />

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
        {TARGETS.map((t) => (
          <Button
            key={t.key}
            icon={busy === t.key ? undefined : Download}
            loading={busy === t.key}
            onClick={() => download(t)}
            disabled={busy !== null}
            title={ready ? `Then: ${t.run}` : 'Fill in the address and community first'}
          >
            <t.icon size={13} className="mr-1.5 shrink-0" aria-hidden="true" />
            {t.name}
          </Button>
        ))}
      </div>

      {!ready && touched && (
        <p className="ui-meta m-0" style={{ color: 'var(--warning)' }}>
          Both fields are required — the scripts refuse to run without them, so a
          stray copy cannot be pointed at the wrong network.
        </p>
      )}

      <p className="ui-meta m-0">
        After running it, add a credential with this community, then use Discovery
        (or Rescan) to pick the device up.
      </p>
      </div>
    </Modal>
  )
}

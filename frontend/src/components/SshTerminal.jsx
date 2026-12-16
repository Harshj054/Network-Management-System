import { useEffect, useRef, useState } from 'react'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'
import { RotateCcw, LogIn, User, Lock, Hash, AlertTriangle } from 'lucide-react'

// The terminal keeps its own dark canvas regardless of the application theme —
// a shell should not change colour when the UI theme is toggled. These two
// constants keep the surrounding login form visually consistent with it.
const TERMINAL_BG = '#1a1b26'
const TERMINAL_INPUT = {
  paddingLeft: 32,
  background: 'rgba(255,255,255,0.04)',
  borderColor: 'rgba(255,255,255,0.10)',
  color: '#e8e6e3',
}

const DEFAULT_PORTS = { ssh: 22, telnet: 23 }
const PROTO_LABEL = { ssh: 'SSH', telnet: 'Telnet' }
// The last port used for each device and protocol is remembered in this browser.
const portKey = (deviceId, proto = 'ssh') => (proto === 'ssh' ? `nms_ssh_port_${deviceId}` : `nms_${proto}_port_${deviceId}`)

function readSavedPort(deviceId, proto = 'ssh') {
  const fallback = String(DEFAULT_PORTS[proto])
  try {
    const raw = localStorage.getItem(portKey(deviceId, proto))
    if (raw === null) return fallback
    const n = Number(raw)
    return Number.isInteger(n) && n >= 1 && n <= 65535 ? String(n) : fallback
  } catch {
    return fallback
  }
}

function validPort(value) {
  const text = String(value).trim()
  if (!/^\d+$/.test(text)) return null
  const n = Number(text)
  return n >= 1 && n <= 65535 ? n : null
}

export default function SshTerminal({ deviceId, token, savedCred }) {
  const containerRef = useRef(null)
  const termRef = useRef(null)
  const fitRef = useRef(null)
  const wsRef = useRef(null)

  const [phase, setPhase] = useState('login')
  // SSH, or Telnet for devices without it (Task 5.2). Same checks and audit.
  const [protocol, setProtocol] = useState('ssh')
  const telnet = protocol === 'telnet'
  const [username, setUsername] = useState(savedCred?.username || '')
  const [password, setPassword] = useState('')
  const [port, setPort] = useState(() => readSavedPort(deviceId))
  const portNumber = validPort(port)
  /* Pre-selected when the device has a linked SSH profile: the point of
     attaching one is not to retype it. Still a deliberate Connect click
     rather than an automatic session, and unticking reveals the manual
     fields. */
  const [useProfileCreds, setUseProfileCreds] = useState(Boolean(savedCred))
  const [connectTrigger, setConnectTrigger] = useState(0)

  useEffect(() => {
    if (savedCred?.username) setUsername(savedCred.username)
    // A profile attached after this panel mounted should still be offered.
    if (savedCred) setUseProfileCreds(true)
  }, [savedCred])

  // This effect runs after phase leaves 'login' and the container div is in the DOM
  useEffect(() => {
    if (connectTrigger === 0 || phase === 'login') return
    const container = containerRef.current
    if (!container || !deviceId || !token) return

    if (termRef.current) {
      termRef.current.dispose()
      termRef.current = null
    }
    container.innerHTML = ''

    const term = new Terminal({
      cursorBlink: true,
      fontSize: 14,
      fontFamily: 'ui-monospace, "Cascadia Code", "Fira Code", Consolas, monospace',
      theme: {
        background: '#1a1b26',
        foreground: '#c0caf5',
        cursor: '#c0caf5',
        selectionBackground: '#33467c',
        black: '#15161e',
        red: '#f7768e',
        green: '#9ece6a',
        yellow: '#e0af68',
        blue: '#7aa2f7',
        magenta: '#bb9af7',
        cyan: '#7dcfff',
        white: '#a9b1d6',
      },
      scrollback: 5000,
    })

    const fitAddon = new FitAddon()
    term.loadAddon(fitAddon)
    term.open(container)
    fitAddon.fit()
    termRef.current = term
    fitRef.current = fitAddon

    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
    const wsUrl = `${proto}://${window.location.host}/api/ws/${protocol}/${deviceId}`

    const ws = new WebSocket(wsUrl)
    wsRef.current = ws

    ws.onopen = () => {
      // Auth/credentials go over the socket as the first message, not the
      // URL -- keeps the JWT and any SSH password out of access logs and
      // browser history.
      ws.send(JSON.stringify({
        token,
        ssh_user: !useProfileCreds && username ? username : null,
        ssh_pass: !useProfileCreds && username ? password : null,
        ssh_port: portNumber ?? DEFAULT_PORTS[protocol],
      }))
      term.writeln(`\x1b[90m--- Establishing ${PROTO_LABEL[protocol]} session... ---\x1b[0m`)
      setPhase('connected')
    }

    ws.onmessage = (event) => {
      term.write(event.data)
    }

    ws.onclose = () => {
      term.writeln('')
      term.writeln('\x1b[90m--- Session ended ---\x1b[0m')
      setPhase('disconnected')
    }

    ws.onerror = () => {
      term.writeln('\x1b[31m--- Connection error ---\x1b[0m')
      setPhase('disconnected')
    }

    term.onData((data) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(data)
      }
    })

    const handleResize = () => fitAddon.fit()
    window.addEventListener('resize', handleResize)

    return () => {
      window.removeEventListener('resize', handleResize)
      ws.close()
      term.dispose()
      termRef.current = null
    }
  }, [connectTrigger])

  const handleConnect = (e) => {
    e.preventDefault()
    if (portNumber === null) return
    try { localStorage.setItem(portKey(deviceId, protocol), String(portNumber)) } catch { /* not remembered */ }
    setPhase('connecting')
    // Small delay to let React render the container div before we try to use it
    setTimeout(() => setConnectTrigger((c) => c + 1), 50)
  }

  const switchProtocol = (p) => {
    setProtocol(p)
    setPort(readSavedPort(deviceId, p))
  }

  const handleReconnect = () => {
    setConnectTrigger((c) => c + 1)
  }

  const handleNewLogin = () => {
    wsRef.current?.close()
    setPhase('login')
    setPassword('')
  }

  if (phase === 'login') {
    return (
      <div
        className="w-full h-full rounded-lg flex items-center justify-center overflow-y-auto p-6"
        style={{ backgroundColor: TERMINAL_BG }}
      >
        <form onSubmit={handleConnect} className="w-full max-w-xs space-y-4">
          <div className="text-center mb-6">
            <div
              className="inline-flex items-center justify-center mb-3"
              style={{
                width: 44, height: 44,
                borderRadius: 'var(--r-lg)',
                background: 'var(--accent-dim)',
                color: 'var(--accent)',
              }}
            >
              <LogIn size={20} aria-hidden="true" />
            </div>
            <h3 className="text-[15px] font-semibold" style={{ color: '#e8e6e3' }}>{PROTO_LABEL[protocol]} session</h3>
            <p className="text-[11.5px] mt-1" style={{ color: '#8a8580' }}>
              Authenticate to open an interactive shell
            </p>
          </div>

          <div role="radiogroup" aria-label="Protocol" className="flex gap-1 p-1" style={{ borderRadius: 'var(--r-md)', background: 'rgba(255,255,255,0.04)' }}>
            {['ssh', 'telnet'].map((p) => (
              <button
                key={p}
                type="button"
                role="radio"
                aria-checked={protocol === p}
                onClick={() => switchProtocol(p)}
                className="flex-1 text-[12.5px] font-medium py-1.5"
                style={{
                  borderRadius: 'var(--r-sm)',
                  background: protocol === p ? 'var(--accent-dim)' : 'transparent',
                  color: protocol === p ? 'var(--accent)' : '#8a8580',
                  border: 'none',
                  cursor: 'pointer',
                }}
              >
                {PROTO_LABEL[p]}
              </button>
            ))}
          </div>

          {telnet && (
            <div className="flex items-start gap-2 px-3 py-2 text-[11.5px]" role="note"
                 style={{ borderRadius: 'var(--r-md)', background: 'rgba(224,175,104,0.10)', border: '1px solid rgba(224,175,104,0.35)', color: '#e0af68' }}>
              <AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
              <span>Telnet is unencrypted: everything, including the password, crosses the network in clear text. Use SSH where the device supports it.</span>
            </div>
          )}

          {savedCred && (
            <label
              className="flex items-start gap-2.5 px-3 py-2.5 cursor-pointer"
              style={{
                borderRadius: 'var(--r-md)',
                background: 'rgba(255,255,255,0.03)',
                border: `1px solid ${useProfileCreds ? 'var(--accent)' : 'rgba(255,255,255,0.10)'}`,
                transition: 'border-color var(--dur-fast) var(--ease)',
              }}
            >
              <input
                type="checkbox"
                checked={useProfileCreds}
                onChange={(e) => setUseProfileCreds(e.target.checked)}
                className="ui-check mt-0.5"
              />
              <span className="text-[12.5px]" style={{ color: '#c9c5c0' }}>
                Use saved profile{' '}
                <span className="font-mono" style={{ color: 'var(--accent)' }}>{savedCred.name}</span>
                {savedCred.username && (
                  <span style={{ color: '#8a8580' }}> ({savedCred.username})</span>
                )}
              </span>
            </label>
          )}

          {!useProfileCreds && (
            <>
              <div>
                <label htmlFor="ssh-username" className="block text-[11.5px] font-medium mb-1.5" style={{ color: '#8a8580' }}>
                  Username
                </label>
                <div className="relative flex items-center">
                  <User size={14} className="absolute left-3" style={{ color: '#6a655f' }} aria-hidden="true" />
                  <input
                    id="ssh-username"
                    type="text"
                    value={username}
                    onChange={(e) => setUsername(e.target.value)}
                    className="ui-input"
                    style={TERMINAL_INPUT}
                    placeholder={telnet ? 'optional' : 'root'}
                    required={!useProfileCreds && !telnet}
                    autoComplete="off"
                    autoFocus
                  />
                </div>
              </div>
              <div>
                <label htmlFor="ssh-password" className="block text-[11.5px] font-medium mb-1.5" style={{ color: '#8a8580' }}>
                  Password
                </label>
                <div className="relative flex items-center">
                  <Lock size={14} className="absolute left-3" style={{ color: '#6a655f' }} aria-hidden="true" />
                  <input
                    id="ssh-password"
                    type="password"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    className="ui-input"
                    style={TERMINAL_INPUT}
                    placeholder="••••••••"
                    autoComplete="off"
                  />
                </div>
              </div>
            </>
          )}

          <div>
            <label htmlFor="ssh-port" className="block text-[11.5px] font-medium mb-1.5" style={{ color: '#8a8580' }}>
              Port
            </label>
            <div className="relative flex items-center">
              <Hash size={14} className="absolute left-3" style={{ color: '#6a655f' }} aria-hidden="true" />
              <input
                id="ssh-port"
                type="text"
                inputMode="numeric"
                value={port}
                onChange={(e) => setPort(e.target.value.replace(/[^\d]/g, '').slice(0, 5))}
                className="ui-input font-mono"
                style={{
                  ...TERMINAL_INPUT,
                  ...(portNumber === null ? { borderColor: '#f7768e', boxShadow: '0 0 0 1px #f7768e' } : null),
                }}
                placeholder={String(DEFAULT_PORTS[protocol])}
                required
                autoComplete="off"
                aria-invalid={portNumber === null || undefined}
                aria-describedby="ssh-port-help"
              />
            </div>
            <p id="ssh-port-help" className="text-[10.5px] mt-1" style={{ color: portNumber === null ? '#f7768e' : '#6a655f' }}>
              {portNumber === null ? 'Enter a port from 1 to 65535.' : `Default is ${DEFAULT_PORTS[protocol]}. Remembered for this device.`}
            </p>
          </div>

          <button
            type="submit"
            className="ui-btn ui-btn-primary ui-btn-block"
            disabled={portNumber === null}
            style={portNumber === null ? { opacity: 0.45, cursor: 'not-allowed' } : undefined}
          >
            <LogIn size={15} aria-hidden="true" />
            Connect
          </button>

          <p className="text-[10.5px] text-center leading-relaxed" style={{ color: '#6a655f' }}>
            {telnet
              ? 'Leave the username empty to log in at the device prompt. A username given here is typed at the login prompt for you.'
              : 'Credentials are sent over the encrypted session channel and are never written to the URL.'}
          </p>
        </form>
      </div>
    )
  }

  return (
    <div className="relative w-full h-full">
      <div
        ref={containerRef}
        className="w-full h-full rounded-lg overflow-hidden"
        style={{ backgroundColor: TERMINAL_BG }}
      />
      {phase === 'disconnected' && (
        <div className="absolute bottom-5 left-1/2 -translate-x-1/2 z-10 flex gap-2 anim-fade-in">
          <button onClick={handleReconnect} className="ui-btn ui-btn-primary" style={{ boxShadow: 'var(--elev-3)' }}>
            <RotateCcw size={15} aria-hidden="true" />
            Reconnect
          </button>
          <button
            onClick={handleNewLogin}
            className="ui-btn"
            style={{
              boxShadow: 'var(--elev-3)',
              background: '#2a2b3a',
              borderColor: 'rgba(255,255,255,0.12)',
              color: '#e8e6e3',
            }}
          >
            <LogIn size={15} aria-hidden="true" />
            New login
          </button>
        </div>
      )}
    </div>
  )
}

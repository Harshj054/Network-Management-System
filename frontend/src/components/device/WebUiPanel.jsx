import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ArrowLeft, ExternalLink, Globe, Loader2, Maximize2, Minimize2, RotateCw } from 'lucide-react'
import { Button, IconButton, StatusBadge, friendlyError } from '../ui'
import api from '../../api'

/* The device's pages are fetched by the NMS server, not by the viewer's
   browser: the frame loads the NMS's web UI proxy (backend/webui_proxy.py),
   which is served on a port of its own per session. That port is a separate
   origin from the NMS, so allow-same-origin gives the device page only its
   own origin and it cannot read the NMS's login. The sandbox omits
   allow-top-navigation so a device page cannot navigate the NMS away. */
const FRAME_SANDBOX =
  'allow-same-origin allow-scripts allow-forms allow-popups allow-downloads allow-modals'

const DEFAULT_PORT = { https: 443, http: 80 }
const DEFAULT_TARGET = { mode: 'https', scheme: 'https', port: 443 }

// How each device was last opened is remembered in this browser.
const targetKey = (deviceId) => `nms_webui_target_${deviceId}`

const validPort = (n) => Number.isInteger(n) && n >= 1 && n <= 65535

function readSavedTarget(deviceId) {
  try {
    const t = JSON.parse(localStorage.getItem(targetKey(deviceId)) || 'null')
    if (t && ['http', 'https', 'custom'].includes(t.mode) &&
        ['http', 'https'].includes(t.scheme) && validPort(t.port)) {
      return t
    }
  } catch { /* fall through to the default */ }
  return DEFAULT_TARGET
}

function saveTarget(deviceId, target) {
  try { localStorage.setItem(targetKey(deviceId), JSON.stringify(target)) } catch { /* not remembered */ }
}

/* The port is left out of the URL when it is the scheme's default, so the
   address shown is the one a person would type. */
function buildUrl(host, { scheme, port }) {
  return port === DEFAULT_PORT[scheme] ? `${scheme}://${host}/` : `${scheme}://${host}:${port}/`
}

const canFullscreen = () => typeof document !== 'undefined' &&
  document.fullscreenEnabled && typeof document.documentElement.requestFullscreen === 'function'

/* startFullPage: opened from the inventory's "Open web UI". The browser only
   allows its real full screen after a click on this page, so this opens as
   the window-filling overlay instead; onBack then puts a Back button in the
   bar. onFullPageExit is told when the overlay is closed. */
export default function WebUiPanel({
  deviceId, ipAddress, name, status, startFullPage = false, onBack, onFullPageExit,
}) {
  const panelRef = useRef(null)
  const frameRef = useRef(null)
  // 'native' is the browser's own full screen; 'overlay' is the fallback for
  // browsers without the Fullscreen API (iPhone Safari), drawn over the page.
  const [fullscreen, setFullscreen] = useState(startFullPage ? 'overlay' : null)
  const [reloadCount, setReloadCount] = useState(0)
  // What the frame shows, and the form that picks it. The custom port only
  // takes effect on Open, so a half-typed port never loads a page.
  const [target, setTarget] = useState(() => readSavedTarget(deviceId))
  const [mode, setMode] = useState(target.mode)
  const [customScheme, setCustomScheme] = useState(target.mode === 'custom' ? target.scheme : 'https')
  const [customPort, setCustomPort] = useState(target.mode === 'custom' ? String(target.port) : '')

  const host = ipAddress.includes(':') ? `[${ipAddress}]` : ipAddress
  const url = buildUrl(host, target)

  const portText = customPort.trim()
  const portNumber = /^\d+$/.test(portText) ? Number(portText) : null
  const portError = portText && !validPort(portNumber) ? 'Enter a port from 1 to 65535' : null
  const customIsShown = target.mode === 'custom' &&
    target.scheme === customScheme && target.port === portNumber

  /* A proxy session for what is shown. Keyed by the target, so a stale answer
     for a previous protocol or port is never used, and a change of target
     reads as "connecting" without resetting anything. */
  const targetKey = `${deviceId}:${target.scheme}:${target.port}`
  const [session, setSession] = useState(null) // { key, src } | { key, error }
  useEffect(() => {
    let cancelled = false
    api.post(`/devices/${deviceId}/webui-session`, { scheme: target.scheme, port: target.port })
      .then((res) => {
        if (cancelled) return
        // The proxy speaks HTTP on its own port of the NMS host.
        const src = `http://${window.location.hostname}:${res.data.proxy_port}${res.data.auth_path}`
        setSession({ key: targetKey, src })
      })
      .catch((err) => { if (!cancelled) setSession({ key: targetKey, error: friendlyError(err) }) })
    return () => { cancelled = true }
  }, [deviceId, target.scheme, target.port, targetKey])
  const current = session && session.key === targetKey ? session : null

  /* FortiGate's web app checks window.parent: when it finds one it posts
     FOS_WEBUI_BOOTSTRAP and waits for the host to answer before it renders.
     Top-level tabs have no parent and boot straight away, which is why the
     same session works there. Answer the handshake from our own frame; any
     JSON message satisfies the device app, so keep the reply empty. */
  useEffect(() => {
    const onMessage = (event) => {
      const frame = frameRef.current
      if (!frame || event.source !== frame.contentWindow) return
      if (event.data !== 'FOS_WEBUI_BOOTSTRAP') return
      event.source.postMessage('{}', event.origin === 'null' ? '*' : event.origin)
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [])

  // The proxy is plain HTTP; inside an NMS served over HTTPS that is mixed
  // content, which browsers block.
  const mixedContent = window.location.protocol === 'https:'
  const frameError = mixedContent
    ? 'The NMS is served over HTTPS, and this browser will not show the plain-HTTP web UI proxy inside it.'
    : current?.error

  const apply = (next) => {
    setTarget(next)
    saveTarget(deviceId, next)
  }

  const onModeChange = (value) => {
    setMode(value)
    if (value === 'http' || value === 'https') {
      apply({ mode: value, scheme: value, port: DEFAULT_PORT[value] })
    }
  }

  const openCustom = (e) => {
    e.preventDefault()
    if (!validPort(portNumber)) return
    apply({ mode: 'custom', scheme: customScheme, port: portNumber })
    setReloadCount((n) => n + 1)
  }

  /* The browser's full screen is used where it exists: a `position: fixed`
     panel is not enough here, because the page's entrance animation leaves a
     transform on an ancestor, and a transformed ancestor becomes the box that
     a fixed element is placed in -- the panel collapsed inside the page. */
  // Latest callback, so the Esc listener below need not re-subscribe on renders.
  const onExitRef = useRef(onFullPageExit)
  useEffect(() => { onExitRef.current = onFullPageExit })

  const closeOverlay = () => {
    setFullscreen(null)
    onExitRef.current?.()
  }

  const toggleFullscreen = async () => {
    if (fullscreen === 'native') {
      if (document.fullscreenElement) await document.exitFullscreen().catch(() => {})
      return
    }
    if (fullscreen === 'overlay') { closeOverlay(); return }
    if (canFullscreen() && panelRef.current) {
      try {
        await panelRef.current.requestFullscreen({ navigationUI: 'hide' })
        return // state follows the fullscreenchange event
      } catch { /* refused: fall back to the overlay */ }
    }
    setFullscreen('overlay')
  }

  useEffect(() => {
    const el = panelRef.current
    const onChange = () => {
      setFullscreen(document.fullscreenElement && document.fullscreenElement === panelRef.current
        ? 'native' : null)
    }
    document.addEventListener('fullscreenchange', onChange)
    return () => {
      document.removeEventListener('fullscreenchange', onChange)
      // Leaving the tab while full screen must not leave the browser in it.
      if (el && document.fullscreenElement === el) {
        document.exitFullscreen().catch(() => {})
      }
    }
  }, [])

  // The overlay fallback has no browser-provided Esc, and the page behind it
  // must not scroll.
  useEffect(() => {
    if (fullscreen !== 'overlay') return
    const onKey = (e) => {
      if (e.key !== 'Escape') return
      setFullscreen(null)
      onExitRef.current?.()
    }
    const overflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    document.addEventListener('keydown', onKey)
    return () => {
      document.body.style.overflow = overflow
      document.removeEventListener('keydown', onKey)
    }
  }, [fullscreen])

  const panel = (
    <div
      ref={panelRef}
      className={`webui-panel card-table overflow-hidden flex flex-col${fullscreen ? ' is-fullscreen' : ''}${fullscreen === 'overlay' ? ' is-overlay' : ''}`}
    >
      <div className="webui-bar shrink-0">
        {onBack && fullscreen && (
          <Button size="sm" variant="ghost" icon={ArrowLeft} onClick={onBack} className="webui-back">
            Back
          </Button>
        )}
        <div className="webui-title">
          <Globe size={14} style={{ color: 'var(--accent-text)' }} aria-hidden="true" />
          <span className="text-[12px] font-mono truncate" style={{ color: 'var(--text-primary)' }}>
            {name}
          </span>
        </div>

        {/* Reads as a browser's address bar: how to connect, then the address. */}
        <form
          className={`webui-addr${portError ? ' has-error' : ''}`}
          onSubmit={openCustom}
          aria-label="Address of the device web UI"
        >
          <select
            id="webui-mode"
            className="webui-addr-mode"
            value={mode}
            onChange={(e) => onModeChange(e.target.value)}
            aria-label="Open with"
          >
            <option value="https">HTTPS · 443</option>
            <option value="http">HTTP · 80</option>
            <option value="custom">Custom port</option>
          </select>
          {mode === 'custom' ? (
            <>
              <select
                className="webui-addr-scheme"
                aria-label="Protocol for the custom port"
                value={customScheme}
                onChange={(e) => setCustomScheme(e.target.value)}
              >
                <option value="https">https</option>
                <option value="http">http</option>
              </select>
              <span className="webui-addr-host" title={ipAddress}>://{host}:</span>
              <input
                id="webui-port"
                className="webui-addr-port"
                inputMode="numeric"
                placeholder="port"
                aria-label="Port"
                aria-invalid={portError ? 'true' : undefined}
                title={portError || 'Port, 1 to 65535'}
                value={customPort}
                onChange={(e) => setCustomPort(e.target.value.replace(/[^\d]/g, '').slice(0, 5))}
                autoFocus={target.mode !== 'custom'}
              />
              <button type="submit" className="webui-addr-go" disabled={!validPort(portNumber)}>
                {customIsShown ? 'Reload' : 'Open'}
              </button>
            </>
          ) : (
            <span className="webui-addr-url" title={url}>{url}</span>
          )}
        </form>

        <div className="webui-actions">
          <StatusBadge status={status || 'unknown'} />
          <IconButton
            icon={RotateCw}
            label="Reload"
            onClick={() => setReloadCount((n) => n + 1)}
            size="sm"
          />
          <IconButton
            icon={ExternalLink}
            label="Open in new tab"
            onClick={() => current?.src && window.open(current.src, '_blank', 'noopener,noreferrer')}
            disabled={!current?.src}
            size="sm"
          />
          <IconButton
            icon={fullscreen ? Minimize2 : Maximize2}
            label={fullscreen ? 'Exit full screen (Esc)' : 'Full screen'}
            onClick={toggleFullscreen}
            size="sm"
          />
        </div>
      </div>

      {portError && (
        <div className="webui-note shrink-0" style={{ color: 'var(--danger)' }}>{portError}.</div>
      )}
      {/* Reachability problems (no web server on that port, refused, timed
          out) are reported by the proxy as a page inside the frame. */}
      {frameError ? (
        <div className="webui-state">
          <p className="webui-state-title">Could not open the web UI</p>
          <p className="ui-help m-0">{frameError}</p>
        </div>
      ) : current?.src ? (
        <iframe
          ref={frameRef}
          // The src stays the same when the session is retargeted (same port and
          // link), so the target is part of the key to make the frame reload.
          key={`${current.key}#${reloadCount}`}
          src={current.src}
          title={`Web UI of ${name}`}
          sandbox={FRAME_SANDBOX}
          referrerPolicy="no-referrer"
          className="flex-1 min-h-0 w-full"
          style={{ border: 0, background: '#fff' }}
        />
      ) : (
        <div className="webui-state" role="status">
          <Loader2 size={18} className="animate-spin" style={{ color: 'var(--accent-text)' }} aria-hidden="true" />
          <p className="ui-help m-0">Connecting to {url} through the NMS server…</p>
        </div>
      )}
    </div>
  )

  // The overlay is moved to <body>, out of the transformed ancestor.
  return fullscreen === 'overlay' ? createPortal(panel, document.body) : panel
}

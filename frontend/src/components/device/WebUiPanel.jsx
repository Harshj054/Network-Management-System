import { useEffect, useState } from 'react'
import { ExternalLink, Globe, Maximize2, Minimize2, RotateCw } from 'lucide-react'
import { IconButton, StatusBadge } from '../ui'

/* The frame is loaded by the viewer's browser, not by the NMS, so it needs a
   route from their machine to the device. The sandbox omits
   allow-top-navigation so a device page cannot navigate the NMS away.
   allow-same-origin only gives the page its own origin, which differs from the
   NMS's because the scheme and port differ. */
const FRAME_SANDBOX =
  'allow-same-origin allow-scripts allow-forms allow-popups allow-downloads allow-modals'

export default function WebUiPanel({ ipAddress, name, status }) {
  const [maximised, setMaximised] = useState(false)
  const [reloadCount, setReloadCount] = useState(0)

  const host = ipAddress.includes(':') ? `[${ipAddress}]` : ipAddress
  const url = `https://${host}:443/`

  useEffect(() => {
    if (!maximised) return
    const onKey = (e) => { if (e.key === 'Escape') setMaximised(false) }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [maximised])

  return (
    <div
      className="card-table overflow-hidden flex flex-col"
      style={maximised
        ? {
          position: 'fixed', inset: 12, zIndex: 90,
          boxShadow: 'var(--elev-3)', background: 'var(--bg-surface)',
        }
        : { height: 'calc(100vh - 250px)', minHeight: 420 }}
    >
      <div
        className="flex items-center justify-between gap-3 px-3.5 shrink-0"
        style={{ height: 40, borderBottom: '1px solid var(--border)', background: 'var(--bg-elevated)' }}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <Globe size={14} style={{ color: 'var(--accent-text)' }} aria-hidden="true" />
          <span className="text-[12px] font-mono truncate" style={{ color: 'var(--text-primary)' }}>
            {name}
          </span>
          <span className="ui-meta font-mono truncate">{url}</span>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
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
            onClick={() => window.open(url, '_blank', 'noopener,noreferrer')}
            size="sm"
          />
          <IconButton
            icon={maximised ? Minimize2 : Maximize2}
            label={maximised ? 'Exit full screen (Esc)' : 'Full screen'}
            onClick={() => setMaximised((v) => !v)}
            size="sm"
          />
        </div>
      </div>
      {/* Always shown: a browser does not tell the parent page when a
          cross-origin frame fails, so this state cannot be detected. */}
      <div
        className="ui-meta px-3.5 py-1.5 shrink-0"
        style={{ borderBottom: '1px solid var(--border)' }}
      >
        Blank or showing an error? The device may have no web UI on port 443, use an untrusted
        certificate, or refuse to be embedded. Use Open in new tab, and accept any certificate
        warning there before reloading.
      </div>
      <iframe
        key={reloadCount}
        src={url}
        title={`Web UI of ${name}`}
        sandbox={FRAME_SANDBOX}
        referrerPolicy="no-referrer"
        className="flex-1 min-h-0 w-full"
        style={{ border: 0, background: '#fff' }}
      />
    </div>
  )
}

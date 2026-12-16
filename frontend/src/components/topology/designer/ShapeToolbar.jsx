import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowUpRight, Cloud, Image as ImageIcon, LayoutGrid, Minus, MousePointer2, Square,
  SquareDashed, Circle, Trash2, Type, Upload,
} from 'lucide-react'
import api from '../../../api'
import { friendlyError, useToast } from '../../ui'
import { assetUrl, SHAPE_KINDS, svgSrc } from './shapes'

const ICONS = {
  rect: Square, ellipse: Circle, cloud: Cloud, zone: SquareDashed, text: Type, line: Minus, arrow: ArrowUpRight,
}

function Thumb({ id, name }) {
  const [src, setSrc] = useState(null)
  useEffect(() => {
    let live = true
    assetUrl(id).then((u) => { if (live) setSrc(u) }).catch(() => {})
    return () => { live = false }
  }, [id])
  return src ? <img src={src} alt={name} /> : <span style={{ width: 40, height: 40 }} />
}

/** Click a tool, then click the canvas to drop it there. */
export default function ShapeToolbar({ tool, onTool, stencils, canDeleteAsset }) {
  const toast = useToast()
  const [open, setOpen] = useState(null) // 'stencils' | 'images'
  const [assets, setAssets] = useState([])
  const [uploading, setUploading] = useState(false)
  const fileRef = useRef(null)
  const wrapRef = useRef(null)

  const byVendor = useMemo(() => {
    const m = new Map()
    for (const s of stencils) {
      if (!m.has(s.vendor_label)) m.set(s.vendor_label, [])
      m.get(s.vendor_label).push(s)
    }
    return [...m.entries()]
  }, [stencils])

  const loadAssets = () => api.get('/topology/assets').then((r) => setAssets(r.data)).catch(() => {})

  useEffect(() => {
    if (!open) return undefined
    const close = (e) => { if (!wrapRef.current?.contains(e.target)) setOpen(null) }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [open])

  const toggle = (which) => {
    if (which === 'images' && open !== 'images') loadAssets()
    setOpen((o) => (o === which ? null : which))
  }

  const upload = async (file) => {
    if (!file) return
    const fd = new FormData()
    fd.append('file', file)
    fd.append('name', file.name.replace(/\.[^.]+$/, ''))
    setUploading(true)
    try {
      const res = await api.post('/topology/assets', fd)
      setAssets((a) => [res.data, ...a.filter((x) => x.id !== res.data.id)])
      onTool({ kind: 'image', asset_id: res.data.id, w: Math.min(res.data.width || 160, 320), h: Math.min(res.data.height || 120, 240) })
      toast.success('Image uploaded', 'Click the canvas to place it.')
    } catch (err) {
      toast.error('Could not upload that image', friendlyError(err, 'Use a PNG, JPEG, GIF or WebP up to 4 MB.'))
    } finally {
      setUploading(false)
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  const removeAsset = async (a) => {
    try {
      await api.delete(`/topology/assets/${a.id}`)
      setAssets((xs) => xs.filter((x) => x.id !== a.id))
    } catch (err) {
      toast.error('Could not delete that image', friendlyError(err, 'Please try again.'))
    }
  }

  const pressed = (k) => (tool && tool.kind === k ? 'true' : 'false')

  return (
    <div className="dz-toolbar" ref={wrapRef} style={{ position: 'relative' }}>
      <button type="button" className="dz-tool" aria-pressed={tool ? 'false' : 'true'} onClick={() => onTool(null)} title="Select and move">
        <MousePointer2 size={14} />
      </button>
      {SHAPE_KINDS.map(({ kind, label }) => {
        const Icon = ICONS[kind]
        return (
          <button key={kind} type="button" className="dz-tool" aria-pressed={pressed(kind)}
            title={`${label}: click the canvas to place`} aria-label={label}
            onClick={() => onTool(tool?.kind === kind ? null : { kind })}>
            <Icon size={14} />
          </button>
        )
      })}
      <button type="button" className="dz-tool" aria-pressed={pressed('stencil')} onClick={() => toggle('stencils')} title="Vendor stencils">
        <LayoutGrid size={14} /> Stencils
      </button>
      <button type="button" className="dz-tool" aria-pressed={pressed('image')} onClick={() => toggle('images')} title="Images">
        <ImageIcon size={14} /> Images
      </button>

      {open === 'stencils' && (
        <div className="dz-popover" role="dialog" aria-label="Stencils">
          {byVendor.map(([vendor, list]) => (
            <div key={vendor}>
              <div className="dz-vendor">{vendor}</div>
              <div className="dz-grid">
                {list.map((s) => (
                  <button key={s.key} type="button" title={s.label}
                    aria-pressed={tool?.stencil === s.key ? 'true' : 'false'}
                    onClick={() => { onTool({ kind: 'stencil', stencil: s.key }); setOpen(null) }}>
                    <img src={svgSrc(s.svg)} alt="" />
                    <span>{s.glyph.replace('_', ' ')}</span>
                  </button>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}

      {open === 'images' && (
        <div className="dz-popover" role="dialog" aria-label="Images">
          <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/gif,image/webp" hidden
            onChange={(e) => upload(e.target.files?.[0])} />
          <button type="button" className="dz-tool" disabled={uploading} onClick={() => fileRef.current?.click()}>
            <Upload size={14} /> {uploading ? 'Uploading…' : 'Upload image'}
          </button>
          <p className="ui-help" style={{ margin: '6px 0' }}>PNG, JPEG, GIF or WebP, up to 4 MB. Images are checked and re-encoded on the server.</p>
          {assets.length === 0 ? <p className="ui-meta">No images yet.</p> : (
            <div className="dz-grid">
              {assets.map((a) => (
                <div key={a.id} style={{ position: 'relative' }}>
                  <button type="button" title={a.name}
                    onClick={() => { onTool({ kind: 'image', asset_id: a.id, w: Math.min(a.width || 160, 320), h: Math.min(a.height || 120, 240) }); setOpen(null) }}>
                    <Thumb id={a.id} name={a.name} />
                    <span>{a.name.slice(0, 12)}</span>
                  </button>
                  {canDeleteAsset && (
                    <button type="button" aria-label={`Delete ${a.name}`} title="Delete image"
                      style={{ position: 'absolute', top: -4, right: -4, padding: 2, border: 0, background: 'var(--bg-elevated)', borderRadius: 4, cursor: 'pointer' }}
                      onClick={() => removeAsset(a)}>
                      <Trash2 size={11} />
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

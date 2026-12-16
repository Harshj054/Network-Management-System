/* Free shapes on the designed map (Task 7.1): conversion between API rows
   and React Flow nodes, defaults per kind and the shared asset cache. */
import api from '../../../api'

export const SHAPE_KINDS = [
  { kind: 'rect', label: 'Rectangle' },
  { kind: 'ellipse', label: 'Ellipse' },
  { kind: 'cloud', label: 'Cloud' },
  { kind: 'zone', label: 'Zone' },
  { kind: 'text', label: 'Text' },
  { kind: 'line', label: 'Line' },
  { kind: 'arrow', label: 'Arrow' },
]

export const DEFAULTS = {
  rect: { w: 160, h: 90, style: { fill: '#e0f2fe', stroke: '#0284c7', stroke_width: 1.5 } },
  ellipse: { w: 140, h: 90, style: { fill: '#ede9fe', stroke: '#7c3aed', stroke_width: 1.5 } },
  cloud: { w: 180, h: 110, style: { fill: '#f1f5f9', stroke: '#64748b', stroke_width: 1.5 }, text: 'Internet' },
  zone: { w: 420, h: 280, style: { fill: '#fef3c7', stroke: '#d97706', stroke_width: 1.5, dash: true, opacity: 0.35 }, text: 'Zone' },
  text: { w: 160, h: 40, style: { font_size: 16, color: '#0f172a' }, text: 'Text' },
  line: { w: 160, h: 0, style: { stroke: '#334155', stroke_width: 2 } },
  arrow: { w: 160, h: 0, style: { stroke: '#334155', stroke_width: 2 } },
  image: { w: 160, h: 120, style: {} },
  stencil: { w: 72, h: 90, style: {} },
}

export const isLine = (kind) => kind === 'line' || kind === 'arrow'

/** Lines are stored as absolute points; the node box is their bounding box. */
export function lineBox(points) {
  const xs = points.map((p) => p[0])
  const ys = points.map((p) => p[1])
  const x = Math.min(...xs)
  const y = Math.min(...ys)
  return { x, y, w: Math.max(Math.max(...xs) - x, 1), h: Math.max(Math.max(...ys) - y, 1) }
}

const PAD = 8 // room for the stroke and endpoint handles around a line

export function toShapeNode(s) {
  let pos = { x: s.x, y: s.y }
  let width = Math.max(s.w, 10)
  let height = Math.max(s.h, 10)
  if (isLine(s.kind) && s.points?.length >= 2) {
    const b = lineBox(s.points)
    pos = { x: b.x - PAD, y: b.y - PAD }
    width = b.w + PAD * 2
    height = b.h + PAD * 2
  }
  const base = s.kind === 'zone' ? -2000 : -1000
  return {
    id: `s-${s.id}`,
    type: 'shape',
    position: pos,
    width,
    height,
    style: { width, height },
    zIndex: base + (s.z || 0),
    data: { shape: s },
  }
}

export function shapeBody(s) {
  const { kind, x, y, w, h, rotation, z, text, style, points, asset_id: assetId, stencil } = s
  return {
    kind, x, y, w, h, rotation: rotation || 0, z: z || 0, text: text || null,
    style: style || {}, points: points || null, asset_id: assetId ?? null, stencil: stencil || null,
  }
}

export const LINE_PAD = PAD

// Asset images need the bearer token, so they are fetched as blobs once.
const urlCache = new Map()
export function assetUrl(id) {
  if (!urlCache.has(id)) {
    urlCache.set(id, api.get(`/topology/assets/${id}/file`, { responseType: 'blob' })
      .then((r) => URL.createObjectURL(r.data))
      .catch((err) => { urlCache.delete(id); throw err }))
  }
  return urlCache.get(id)
}
export function revokeAssetUrls() {
  for (const p of urlCache.values()) p.then((u) => URL.revokeObjectURL(u)).catch(() => {})
  urlCache.clear()
}

export const svgSrc = (svg) => `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`

/** Save a response as a file, named by its Content-Disposition. */
export function downloadBlob(res, fallback) {
  const cd = res.headers?.['content-disposition'] || ''
  const m = /filename="?([^";]+)"?/.exec(cd)
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url
  a.download = m ? m[1] : fallback
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

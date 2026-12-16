import { memo, useEffect, useState } from 'react'
import { NodeResizer, useReactFlow } from '@xyflow/react'
import { useDesigner } from './DesignerContext'
import { assetUrl, isLine, lineBox, LINE_PAD, svgSrc } from './shapes'

const CLOUD = 'M24 54 H77 A15 15 0 0 0 80 24 A22 22 0 0 0 38 16 A17 17 0 0 0 22 30 A12 12 0 0 0 24 54 Z'

function textStyle(st) {
  return {
    fontSize: st.font_size || 13,
    color: st.color || 'var(--text-primary)',
    fontWeight: st.bold ? 700 : 400,
    justifyContent: st.align === 'left' ? 'flex-start' : st.align === 'right' ? 'flex-end' : 'center',
    textAlign: st.align || 'center',
  }
}

function AssetImage({ id, alt }) {
  const [src, setSrc] = useState(null)
  useEffect(() => {
    let live = true
    assetUrl(id).then((u) => { if (live) setSrc(u) }).catch(() => {})
    return () => { live = false }
  }, [id])
  return src ? <img className="dz-img" src={src} alt={alt || ''} draggable={false} />
    : <div className="dz-shape" style={{ border: '1px dashed var(--border)' }} />
}

function LineShape({ shape, selected, canEdit, onLinePoints }) {
  const { screenToFlowPosition } = useReactFlow()
  const [drag, setDrag] = useState(null) // points while an endpoint moves
  const pts = drag || shape.points || [[shape.x, shape.y], [shape.x + shape.w, shape.y]]
  const base = lineBox(shape.points || pts)
  const ox = base.x - LINE_PAD
  const oy = base.y - LINE_PAD
  const st = shape.style || {}
  const stroke = st.stroke || '#334155'
  const markerId = `dz-arrow-${shape.id}`

  const startDrag = (index) => (e) => {
    e.stopPropagation()
    e.preventDefault()
    const target = e.currentTarget
    target.setPointerCapture(e.pointerId)
    let current = pts
    const move = (ev) => {
      const p = screenToFlowPosition({ x: ev.clientX, y: ev.clientY })
      current = current.map((q, i) => (i === index ? [Math.round(p.x), Math.round(p.y)] : q))
      setDrag(current)
    }
    const up = () => {
      target.removeEventListener('pointermove', move)
      target.removeEventListener('pointerup', up)
      setDrag(null)
      onLinePoints(shape.id, current)
    }
    target.addEventListener('pointermove', move)
    target.addEventListener('pointerup', up)
  }

  const rel = pts.map((p) => [p[0] - ox, p[1] - oy])
  return (
    <div className="dz-shape">
      <svg width="100%" height="100%" style={{ overflow: 'visible', position: 'absolute', inset: 0 }}>
        {shape.kind === 'arrow' && (
          <defs>
            <marker id={markerId} markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto-start-reverse">
              <path d="M0,0 L10,5 L0,10 z" fill={stroke} />
            </marker>
          </defs>
        )}
        {/* A wide transparent stroke so the line is easy to grab. */}
        <polyline points={rel.map((p) => p.join(',')).join(' ')} fill="none" stroke="transparent" strokeWidth="12" />
        <polyline
          points={rel.map((p) => p.join(',')).join(' ')}
          fill="none"
          stroke={stroke}
          strokeWidth={st.stroke_width || 2}
          strokeDasharray={st.dash ? '6 4' : undefined}
          opacity={st.opacity ?? 1}
          markerEnd={shape.kind === 'arrow' ? `url(#${markerId})` : undefined}
        />
      </svg>
      {shape.text && (
        <div className="dz-shape-text" style={textStyle(st)}>{shape.text}</div>
      )}
      {selected && canEdit && [0, rel.length - 1].map((i) => (
        <span
          key={i}
          className="dz-endpoint nodrag nopan"
          style={{ left: rel[i][0], top: rel[i][1] }}
          onPointerDown={startDrag(i)}
          title="Drag to move this end"
        />
      ))}
    </div>
  )
}

function ShapeNode({ data, selected }) {
  const { canEdit, stencils, onResizeEnd, onLinePoints } = useDesigner()
  const shape = data.shape
  const st = shape.style || {}

  if (isLine(shape.kind)) {
    return <LineShape shape={shape} selected={selected} canEdit={canEdit} onLinePoints={onLinePoints} />
  }

  const resizer = canEdit && (
    <NodeResizer
      isVisible={selected}
      minWidth={20}
      minHeight={16}
      color="#FF6B2B"
      onResizeEnd={(_e, p) => onResizeEnd(shape.id, p)}
    />
  )
  const rot = shape.rotation ? { transform: `rotate(${shape.rotation}deg)` } : null
  const border = `${st.stroke_width ?? 1.5}px ${st.dash ? 'dashed' : 'solid'} ${st.stroke || 'transparent'}`

  let body
  switch (shape.kind) {
    case 'rect':
    case 'ellipse':
      body = (
        <div className="dz-shape" style={{
          background: st.fill || 'transparent', border, opacity: st.opacity ?? 1,
          borderRadius: shape.kind === 'ellipse' ? '50%' : 4, ...rot,
        }}>
          {shape.text && <div className="dz-shape-text" style={textStyle(st)}>{shape.text}</div>}
        </div>
      )
      break
    case 'zone':
      body = (
        <div className="dz-shape" style={{ ...rot }}>
          <div className="dz-shape" style={{
            position: 'absolute', inset: 0, background: st.fill || 'transparent',
            opacity: st.opacity ?? 0.35, borderRadius: 10,
          }} />
          <div className="dz-shape" style={{ position: 'absolute', inset: 0, border, borderRadius: 10 }} />
          {shape.text && (
            <div className="dz-shape-text dz-zone-label" style={{ ...textStyle(st), justifyContent: 'flex-start', textAlign: 'left' }}>
              {shape.text}
            </div>
          )}
        </div>
      )
      break
    case 'cloud':
      body = (
        <div className="dz-shape" style={{ ...rot }}>
          <svg viewBox="0 0 100 60" preserveAspectRatio="none" width="100%" height="100%" style={{ position: 'absolute', inset: 0 }}>
            <path d={CLOUD} fill={st.fill || '#f1f5f9'} stroke={st.stroke || '#64748b'}
              strokeWidth={st.stroke_width ?? 1.5} vectorEffect="non-scaling-stroke"
              strokeDasharray={st.dash ? '6 4' : undefined} opacity={st.opacity ?? 1} />
          </svg>
          {shape.text && <div className="dz-shape-text" style={textStyle(st)}>{shape.text}</div>}
        </div>
      )
      break
    case 'text':
      body = (
        <div className="dz-shape" style={{ ...rot }}>
          <div className="dz-shape-text" style={textStyle(st)}>{shape.text || 'Text'}</div>
        </div>
      )
      break
    case 'image':
      body = (
        <div className="dz-shape" style={{ opacity: st.opacity ?? 1, ...rot }}>
          {shape.asset_id ? <AssetImage id={shape.asset_id} alt={shape.text} /> : null}
          {shape.text && <div className="dz-shape-text" style={{ ...textStyle(st), alignItems: 'flex-end', top: 'auto', bottom: -20, height: 20 }}>{shape.text}</div>}
        </div>
      )
      break
    case 'stencil': {
      const s = stencils.get(shape.stencil)
      body = (
        <div className="dz-shape dz-stencil" style={{ opacity: st.opacity ?? 1, ...rot }}>
          {s ? <img src={svgSrc(s.svg)} alt={s.label} draggable={false} /> : <div className="dz-shape" style={{ border: '1px dashed var(--border)' }} />}
          <span>{shape.text || s?.label || shape.stencil}</span>
        </div>
      )
      break
    }
    default:
      body = <div className="dz-shape" style={{ border: '1px dashed var(--border)' }} />
  }
  return (
    <>
      {resizer}
      {body}
    </>
  )
}

export default memo(ShapeNode)

import { useEffect, useRef, useState } from 'react'
import { GripVertical, Pencil, Trash2 } from 'lucide-react'
import { GRID, ROW_H } from './constants'
import WidgetView from './WidgetView'
import { compact } from './layout'

const GAP = 10

/**
 * The 12-column dashboard grid. In edit mode a widget moves by dragging
 * its header and resizes from the bottom-right corner; both snap to cells
 * and `onLayout` is called once the pointer is released.
 */
export default function DashboardGrid({ widgets, data, editing, onLayout, onEdit, onDelete }) {
  const boxRef = useRef(null)
  const [width, setWidth] = useState(1200)
  const [live, setLive] = useState(null)       // {id, x, y, w, h} while dragging
  const drag = useRef(null)

  useEffect(() => {
    const el = boxRef.current
    if (!el) return
    const ro = new ResizeObserver(([e]) => setWidth(Math.max(320, e.contentRect.width)))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const colW = (width - GAP * (GRID - 1)) / GRID
  const layout = widgets.map((w) => (live && live.id === w.id ? { ...w, ...live } : w))
  const placed = live ? compact(layout, live.id) : layout
  const rows = Math.max(4, ...placed.map((w) => w.y + w.h)) + (editing ? 2 : 0)

  const start = (e, w, mode) => {
    if (!editing || e.button !== 0) return
    e.preventDefault()
    e.stopPropagation()
    e.currentTarget.setPointerCapture?.(e.pointerId)
    drag.current = { id: w.id, mode, px: e.clientX, py: e.clientY, orig: { x: w.x, y: w.y, w: w.w, h: w.h } }
    setLive({ id: w.id, ...drag.current.orig })
  }
  const move = (e) => {
    const d = drag.current
    if (!d) return
    const dx = Math.round((e.clientX - d.px) / (colW + GAP))
    const dy = Math.round((e.clientY - d.py) / (ROW_H + GAP))
    const o = d.orig
    if (d.mode === 'move') {
      setLive({ id: d.id, w: o.w, h: o.h, x: Math.max(0, Math.min(GRID - o.w, o.x + dx)), y: Math.max(0, o.y + dy) })
    } else {
      setLive({ id: d.id, x: o.x, y: o.y, w: Math.max(1, Math.min(GRID - o.x, o.w + dx)), h: Math.max(1, Math.min(24, o.h + dy)) })
    }
  }
  const end = () => {
    const d = drag.current
    if (!d) return
    drag.current = null
    const result = compact(widgets.map((w) => (live && w.id === live.id ? { ...w, ...live } : w)), d.id)
    setLive(null)
    const changed = result.some((r) => {
      const o = widgets.find((w) => w.id === r.id)
      return !o || o.x !== r.x || o.y !== r.y || o.w !== r.w || o.h !== r.h
    })
    if (changed) onLayout?.(result)
  }

  return (
    <div ref={boxRef} onPointerMove={move} onPointerUp={end} onPointerCancel={end}
      style={{ position: 'relative', height: rows * (ROW_H + GAP) - GAP, touchAction: editing ? 'none' : undefined,
        backgroundImage: editing
          ? `linear-gradient(to right, var(--border-subtle) 1px, transparent 1px)`
          : undefined,
        backgroundSize: editing ? `${colW + GAP}px ${ROW_H + GAP}px` : undefined }}>
      {placed.map((w) => {
        const isLive = live?.id === w.id
        const style = {
          position: 'absolute', left: w.x * (colW + GAP), top: w.y * (ROW_H + GAP),
          width: w.w * colW + (w.w - 1) * GAP, height: w.h * ROW_H + (w.h - 1) * GAP,
          transition: isLive ? 'none' : 'left .15s, top .15s, width .15s, height .15s',
          zIndex: isLive ? 5 : 1, display: 'flex', flexDirection: 'column', padding: 10,
          outline: isLive ? '2px solid var(--accent)' : undefined,
        }
        return (
          <div key={w.id} className="card-glass" style={style}>
            <div onPointerDown={(e) => start(e, w, 'move')}
              style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 6,
                cursor: editing ? 'grab' : 'default', userSelect: 'none' }}>
              {editing && <GripVertical size={14} style={{ color: 'var(--text-muted)' }} aria-hidden="true" />}
              <span style={{ fontWeight: 600, fontSize: 13, flex: 1, minWidth: 0, overflow: 'hidden',
                textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={w.title}>{w.title}</span>
              {editing && (
                <>
                  <button type="button" className="ui-btn-ghost" style={{ padding: 3, borderRadius: 4 }}
                    aria-label={`Edit ${w.title}`} onPointerDown={(e) => e.stopPropagation()}
                    onClick={() => onEdit?.(w)}><Pencil size={13} /></button>
                  <button type="button" className="ui-btn-ghost" style={{ padding: 3, borderRadius: 4, color: 'var(--danger)' }}
                    aria-label={`Delete ${w.title}`} onPointerDown={(e) => e.stopPropagation()}
                    onClick={() => onDelete?.(w)}><Trash2 size={13} /></button>
                </>
              )}
            </div>
            <div style={{ flex: 1, minHeight: 0, pointerEvents: isLive ? 'none' : undefined }}>
              <WidgetView type={w.type} data={data?.[w.id]} />
            </div>
            {editing && (
              <div onPointerDown={(e) => start(e, w, 'resize')} aria-label="Resize" role="presentation"
                style={{ position: 'absolute', right: 2, bottom: 2, width: 14, height: 14, cursor: 'nwse-resize',
                  borderRight: '3px solid var(--text-muted)', borderBottom: '3px solid var(--text-muted)', borderRadius: 2 }} />
            )}
          </div>
        )
      })}
    </div>
  )
}

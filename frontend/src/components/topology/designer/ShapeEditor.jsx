import { ArrowDownToLine, ArrowUpToLine, Trash2 } from 'lucide-react'
import { Button } from '../../ui'
import { isLine } from './shapes'

const KIND_LABEL = {
  rect: 'Rectangle', ellipse: 'Ellipse', cloud: 'Cloud', zone: 'Zone', text: 'Text',
  line: 'Line', arrow: 'Arrow', image: 'Image', stencil: 'Stencil',
}

/** Style for the selected shape; every change is applied at once and saved shortly after. */
export default function ShapeEditor({ shape, canEdit, onChange, onDelete, onRaise, onLower }) {
  const st = shape.style || {}
  const set = (patch) => onChange({ ...shape, style: { ...st, ...patch } })
  const hasFill = ['rect', 'ellipse', 'cloud', 'zone'].includes(shape.kind)
  const hasStroke = hasFill || isLine(shape.kind)

  if (!canEdit) {
    return (
      <div className="tmap-panel dz-editor">
        <p className="tmap-panel-title">{KIND_LABEL[shape.kind]}</p>
        {shape.text && <p className="ui-meta m-0">{shape.text}</p>}
      </div>
    )
  }

  return (
    <div className="tmap-panel dz-editor">
      <p className="tmap-panel-title">{KIND_LABEL[shape.kind]}</p>
      {(
        <textarea
          className="ui-input"
          placeholder={shape.kind === 'stencil' || shape.kind === 'image' ? 'Caption' : 'Text'}
          value={shape.text || ''}
          maxLength={2000}
          onChange={(e) => onChange({ ...shape, text: e.target.value })}
        />
      )}
      {hasFill && (
        <label>Fill
          <span className="flex items-center gap-1">
            <input type="color" value={st.fill && st.fill.startsWith('#') ? st.fill.slice(0, 7) : '#ffffff'}
              onChange={(e) => set({ fill: e.target.value })} aria-label="Fill colour" />
            <button type="button" className="dz-tool" style={{ height: 22 }} onClick={() => set({ fill: 'none' })}>None</button>
          </span>
        </label>
      )}
      {hasStroke && (
        <>
          <label>Line colour
            <input type="color" value={st.stroke && st.stroke.startsWith('#') ? st.stroke.slice(0, 7) : '#334155'}
              onChange={(e) => set({ stroke: e.target.value })} aria-label="Line colour" />
          </label>
          <label>Line width
            <input type="number" className="ui-input" min={0} max={20} step={0.5} value={st.stroke_width ?? 1.5}
              onChange={(e) => set({ stroke_width: Number(e.target.value) })} />
          </label>
          <label>Dashed
            <input type="checkbox" checked={!!st.dash} onChange={(e) => set({ dash: e.target.checked })} />
          </label>
        </>
      )}
      <label>Opacity
        <input type="range" min={0.05} max={1} step={0.05} value={st.opacity ?? 1}
          onChange={(e) => set({ opacity: Number(e.target.value) })} aria-label="Opacity" />
      </label>
      <label>Text size
        <input type="number" className="ui-input" min={6} max={200} value={st.font_size ?? 13}
          onChange={(e) => set({ font_size: Number(e.target.value) })} />
      </label>
      <label>Text colour
        <input type="color" value={st.color && st.color.startsWith('#') ? st.color.slice(0, 7) : '#0f172a'}
          onChange={(e) => set({ color: e.target.value })} aria-label="Text colour" />
      </label>
      <label>Bold
        <input type="checkbox" checked={!!st.bold} onChange={(e) => set({ bold: e.target.checked })} />
      </label>
      <label>Align
        <select className="ui-select" style={{ width: 100 }} value={st.align || 'center'}
          onChange={(e) => set({ align: e.target.value })}>
          <option value="left">Left</option><option value="center">Centre</option><option value="right">Right</option>
        </select>
      </label>
      {!isLine(shape.kind) && (
        <label>Rotation
          <input type="number" className="ui-input" min={-360} max={360} value={shape.rotation || 0}
            onChange={(e) => onChange({ ...shape, rotation: Number(e.target.value) || 0 })} />
        </label>
      )}
      <div className="flex items-center gap-1.5 mt-2">
        <Button size="sm" variant="secondary" icon={ArrowUpToLine} onClick={onRaise} title="Bring forward">Front</Button>
        <Button size="sm" variant="secondary" icon={ArrowDownToLine} onClick={onLower} title="Send backward">Back</Button>
        <Button size="sm" variant="ghost" icon={Trash2} onClick={onDelete}>Delete</Button>
      </div>
    </div>
  )
}

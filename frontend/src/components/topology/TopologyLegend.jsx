import { LINK_LEGEND } from './linkLegend'

/** Link legend overlay for the discovered view: protocol colours and what
 *  the line weight/dash says about confidence. */
export default function TopologyLegend({ legend = LINK_LEGEND, counts = {}, minConfidence, onMinConfidence }) {
  return (
    <div className="ui-card" style={{
      padding: '9px 11px', fontSize: 11, minWidth: 180, background: 'var(--bg-elevated)',
      border: '1px solid var(--border)', borderRadius: 9, boxShadow: 'var(--elev-2)',
    }}>
      <div style={{ fontWeight: 600, marginBottom: 6, color: 'var(--text-primary)' }}>Links</div>
      {legend.map((l) => (
        <div key={l.protocol} style={{ display: 'flex', alignItems: 'center', gap: 7, marginBottom: 3, color: 'var(--text-secondary)' }}>
          <svg width="24" height="6" aria-hidden="true">
            <line x1="0" y1="3" x2="24" y2="3" stroke={l.color} strokeWidth="2.2"
              strokeDasharray={l.protocol === 'manual' ? '5 4' : (l.confidence ?? 0) >= 70 ? undefined : '6 4'} />
          </svg>
          <span style={{ flex: 1 }}>{l.label}</span>
          <span style={{ color: 'var(--text-muted)', fontVariantNumeric: 'tabular-nums' }}>
            {l.confidence != null ? `${l.confidence}%` : ''}{counts[l.protocol] ? ` · ${counts[l.protocol]}` : ''}
          </span>
        </div>
      ))}
      <div style={{ color: 'var(--text-muted)', fontSize: 10, margin: '6px 0 2px' }}>
        Solid ≥ 70% · dashed 30–69% · dotted &lt; 30%
      </div>
      {onMinConfidence && (
        <label style={{ display: 'block', marginTop: 6, color: 'var(--text-secondary)' }}>
          Minimum confidence: <strong>{minConfidence}%</strong>
          <input type="range" min="0" max="95" step="5" value={minConfidence}
            onChange={(e) => onMinConfidence(Number(e.target.value))}
            style={{ width: '100%' }} aria-label="Minimum link confidence" />
        </label>
      )}
    </div>
  )
}

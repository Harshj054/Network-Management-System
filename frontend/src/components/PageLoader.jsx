const MESSAGES = {
  dashboard:   'Gathering network intelligence',
  inventory:   'Loading device inventory',
  device:      'Fetching device telemetry',
  alerts:      'Synchronizing alert data',
  logs:        'Streaming syslog entries',
  topology:    'Mapping network topology',
  discovery:   'Initialising discovery engine',
  credentials: 'Loading credentials vault',
  tab:         'Loading',
  default:     'Connecting',
}

// ── Radar geometry ────────────────────────────────────────────────────────────
const CX = 70, CY = 70, R = 54
const SWEEP_DUR = 2.8   // seconds per revolution

// angle: degrees clockwise from 12 o'clock
function polar(angleDeg, radius = R) {
  const rad = (angleDeg - 90) * (Math.PI / 180)
  return {
    x: +(CX + radius * Math.cos(rad)).toFixed(2),
    y: +(CY + radius * Math.sin(rad)).toFixed(2),
  }
}

// Four blip positions — irregular spacing feels authentic
const BLIPS = [
  { angle: 38,  r: 50, size: 2.6 },
  { angle: 112, r: 52, size: 2.0 },
  { angle: 201, r: 48, size: 2.8 },
  { angle: 310, r: 51, size: 2.2 },
]

// Trailing sector arcs — 3 stacked wedges behind sweep line to fake a gradient
const TRAIL = [
  { degBack: 28, opacity: 0.06 },
  { degBack: 18, opacity: 0.10 },
  { degBack:  8, opacity: 0.16 },
]

const sweepTip  = polar(0)           // top of circle (sweep start position)
const sweepTipX = CX, sweepTipY = CY - R

function trailPath(degBack) {
  const p = polar(-degBack)           // CCW from top
  return `M ${CX},${CY} L ${sweepTipX},${sweepTipY} A ${R},${R} 0 0 0 ${p.x},${p.y} Z`
}

// ── Radar SVG ─────────────────────────────────────────────────────────────────
function RadarSVG() {
  return (
    <svg
      viewBox="0 0 140 140"
      width="140"
      height="140"
      aria-hidden="true"
    >
      <defs>
        <style>{`
          @keyframes nms-radar-sweep {
            from { transform: rotate(0deg);   }
            to   { transform: rotate(360deg); }
          }
          @keyframes nms-radar-fadein {
            from { opacity: 0; }
            to   { opacity: 1; }
          }
        `}</style>
      </defs>

      {/* ── Reference rings — subtle grid ── */}
      {[R, R * 0.67, R * 0.33].map((r, i) => (
        <circle
          key={i}
          cx={CX} cy={CY} r={r}
          fill="none"
          stroke="var(--border)"
          strokeWidth="0.8"
          opacity={0.9 - i * 0.2}
        />
      ))}

      {/* ── Crosshairs ── */}
      <line x1={CX - R} y1={CY} x2={CX + R} y2={CY} stroke="var(--border)" strokeWidth="0.7" opacity="0.5" />
      <line x1={CX} y1={CY - R} x2={CX} y2={CY + R} stroke="var(--border)" strokeWidth="0.7" opacity="0.5" />

      {/* ── Rotating sweep group ── */}
      <g
        style={{
          transformOrigin: `${CX}px ${CY}px`,
          animation: `nms-radar-sweep ${SWEEP_DUR}s linear infinite`,
        }}
      >
        {/* Trailing sector — 3 overlapping wedges to fake angular gradient */}
        {TRAIL.map((t, i) => (
          <path
            key={i}
            d={trailPath(t.degBack)}
            fill="var(--accent)"
            opacity={t.opacity}
          />
        ))}

        {/* Glow line (soft, wide) */}
        <line
          x1={CX} y1={CY}
          x2={sweepTipX} y2={sweepTipY}
          stroke="var(--accent)"
          strokeWidth="4"
          opacity="0.15"
          strokeLinecap="round"
        />

        {/* Main sweep line */}
        <line
          x1={CX} y1={CY}
          x2={sweepTipX} y2={sweepTipY}
          stroke="var(--accent)"
          strokeWidth="1"
          opacity="0.9"
          strokeLinecap="round"
        />
      </g>

      {/* ── Blip dots with SMIL animation ── */}
      {BLIPS.map((b, i) => {
        const pos   = polar(b.angle, b.r)
        const delay = +((b.angle / 360) * SWEEP_DUR).toFixed(3)
        const dur   = `${SWEEP_DUR}s`
        return (
          <g key={i}>
            {/* Halo glow */}
            <circle cx={pos.x} cy={pos.y} r={b.size * 2.2} fill="var(--accent)" opacity="0">
              <animate
                attributeName="opacity"
                values="0;0.35;0"
                keyTimes="0;0.05;1"
                dur={dur}
                begin={`${delay}s`}
                repeatCount="indefinite"
              />
            </circle>
            {/* Core blip */}
            <circle cx={pos.x} cy={pos.y} r={b.size} fill="var(--accent)" opacity="0">
              <animate
                attributeName="opacity"
                values="0;1;0.75;0"
                keyTimes="0;0.04;0.12;1"
                dur={dur}
                begin={`${delay}s`}
                repeatCount="indefinite"
              />
            </circle>
          </g>
        )
      })}

      {/* ── Center point ── */}
      <circle cx={CX} cy={CY} r="2.5" fill="var(--accent)" opacity="0.9" />
      <circle cx={CX} cy={CY} r="1"   fill="var(--bg-base)" />
    </svg>
  )
}

// ── Public component ──────────────────────────────────────────────────────────

/**
 * @param {'dashboard'|'inventory'|'device'|'alerts'|'logs'|'topology'|'discovery'|'credentials'|'tab'|'default'} variant
 * @param {string=}  label  Override the loading message
 * @param {'page'|'section'|'tab'} size
 */
export default function PageLoader({ variant = 'default', label, size = 'page' }) {
  const msg = label || MESSAGES[variant] || MESSAGES.default

  const minH   = size === 'page' ? '62vh' : size === 'section' ? '280px' : '180px'
  const svgSz  = size === 'tab' ? 96 : 140

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        minHeight: minH,
        gap: 0,
      }}
    >
      {/* Radar — scale down for tab variant */}
      <div style={{ transform: size === 'tab' ? 'scale(0.7)' : 'none', transformOrigin: 'center' }}>
        <RadarSVG />
      </div>

      {/* Label */}
      <p
        style={{
          marginTop: size === 'tab' ? '4px' : '16px',
          fontFamily: "'Fira Code', 'Courier New', monospace",
          fontSize: '10px',
          letterSpacing: '0.2em',
          textTransform: 'uppercase',
          color: 'var(--text-muted)',
        }}
      >
        {msg}
        <Ellipsis />
      </p>
    </div>
  )
}

function Ellipsis() {
  return (
    <>
      <style>{`
        @keyframes nms-dot { 0%,80%,100%{opacity:.15} 40%{opacity:1} }
        .nms-dots span { animation: nms-dot 1.4s ease-in-out infinite; }
        .nms-dots span:nth-child(2) { animation-delay:.18s; }
        .nms-dots span:nth-child(3) { animation-delay:.36s; }
      `}</style>
      <span className="nms-dots" aria-hidden="true" style={{ marginLeft: '3px' }}>
        <span>.</span><span>.</span><span>.</span>
      </span>
    </>
  )
}

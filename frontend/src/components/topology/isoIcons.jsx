/**
 * Isometric device icons for the network map.
 *
 * One standard set: every device is drawn in the same 64x64 box, in the same
 * isometric projection, lit from the same side, in the same casing colours,
 * so a map reads as one diagram however the roles are mixed. The firewall is
 * the one exception in colour, brick, because that is what people look for.
 *
 * Status is not the casing colour (that would make all eight look alike).
 * It is the base the device stands on, plus the glow around the whole icon
 * that CSS adds from `data-status`. Both survive zooming out.
 *
 * Coordinates: x runs to the lower right, y to the lower left, z up. One unit
 * is one viewBox pixel. A device's front faces the lower left (the y = max
 * face), so ports, screens and drive bays are drawn there.
 */

const COS = Math.cos(Math.PI / 6)
const SIN = 0.5
const OX = 32
const OY = 41

const BOX = 64

function iso(x, y, z) {
  return [OX + (x - y) * COS, OY + (x + y) * SIN - z]
}

const r2 = (n) => Math.round(n * 100) / 100
const pts = (list) => list.map(([x, y, z]) => iso(x, y, z).map(r2).join(',')).join(' ')

/** A closed polygon from 3D points. */
function Face({ p, className }) {
  return <polygon points={pts(p)} className={className} />
}

/** An axis-aligned box: top, front (lower left) and side (lower right) faces. */
function Box({ x0, x1, y0, y1, z0 = 0, z1, kind = '' }) {
  const k = kind ? ` iso-${kind}` : ''
  return (
    <g>
      <Face className={`iso-top${k}`} p={[[x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]]} />
      <Face className={`iso-front${k}`} p={[[x0, y1, z1], [x1, y1, z1], [x1, y1, z0], [x0, y1, z0]]} />
      <Face className={`iso-side${k}`} p={[[x1, y0, z1], [x1, y1, z1], [x1, y1, z0], [x1, y0, z0]]} />
    </g>
  )
}

/** Ellipse of a circle of radius r lying flat at height z. */
function flatEllipse(cx, cy, z, r) {
  const [x, y] = iso(cx, cy, z)
  return { cx: r2(x), cy: r2(y), rx: r2(r * COS * Math.SQRT2), ry: r2(r * SIN * Math.SQRT2) }
}

/** An upright cylinder, as a body path and a top ellipse. */
function Cylinder({ cx = 0, cy = 0, r, z0 = 0, z1, kind = '', topKind }) {
  const top = flatEllipse(cx, cy, z1, r)
  const bot = flatEllipse(cx, cy, z0, r)
  const k = kind ? ` iso-${kind}` : ''
  const body = `M${r2(top.cx - top.rx)},${top.cy} L${r2(bot.cx - bot.rx)},${bot.cy} `
    + `A${bot.rx},${bot.ry} 0 0 0 ${r2(bot.cx + bot.rx)},${bot.cy} `
    + `L${r2(top.cx + top.rx)},${top.cy} Z`
  return (
    <g>
      <path d={body} className={`iso-front${k}`} />
      <ellipse {...top} className={`iso-top${topKind ? ` iso-${topKind}` : k}`} />
    </g>
  )
}

/** A flat arrow lying in the plane z, pointing from `from` to `to` (xy). */
function FlatArrow({ from, to, z, w = 1.9, head = 4.4, className = 'iso-mark' }) {
  const dx = to[0] - from[0]
  const dy = to[1] - from[1]
  const len = Math.hypot(dx, dy)
  const ux = dx / len
  const uy = dy / len
  const px = -uy
  const py = ux
  const neck = [to[0] - ux * head, to[1] - uy * head]
  const p = [
    [from[0] + px * w / 2, from[1] + py * w / 2],
    [neck[0] + px * w / 2, neck[1] + py * w / 2],
    [neck[0] + px * w * 1.45, neck[1] + py * w * 1.45],
    [to[0], to[1]],
    [neck[0] - px * w * 1.45, neck[1] - py * w * 1.45],
    [neck[0] - px * w / 2, neck[1] - py * w / 2],
    [from[0] - px * w / 2, from[1] - py * w / 2],
  ]
  return <polygon points={pts(p.map(([x, y]) => [x, y, z]))} className={className} />
}

/** The base a device stands on. Its colour is the device's status. */
function Pad({ a, b }) {
  return <Face className="iso-pad" p={[[-a, -b, 0], [a, -b, 0], [a, b, 0], [-a, b, 0]]} />
}

/* ── The eight devices ─────────────────────────────────────────────────── */

function drawRouter() {
  const h = 10
  const r = 15
  return (
    <>
      <Pad a={19} b={19} />
      <Cylinder r={r} z1={h} />
      {/* Slim light band round the casing, a modern touch. */}
      <ellipse {...flatEllipse(0, 0, h - 0.2, r - 2.2)} className="iso-inset" />
      {/* Out on one diagonal, in on the other. */}
      <FlatArrow from={[2.2, 0]} to={[r - 2.4, 0]} z={h} />
      <FlatArrow from={[-2.2, 0]} to={[-(r - 2.4), 0]} z={h} />
      <FlatArrow from={[0, r - 2.4]} to={[0, 2.4]} z={h} />
      <FlatArrow from={[0, -(r - 2.4)]} to={[0, -2.4]} z={h} />
      {/* Status lights on the front. */}
      <circle cx={r2(iso(0, r, 5)[0] - 4)} cy={r2(iso(0, r, 5)[1] - 0.6)} r="0.9" className="iso-led" />
      <circle cx={r2(iso(0, r, 5)[0])} cy={r2(iso(0, r, 5)[1])} r="0.9" className="iso-led" />
      <circle cx={r2(iso(0, r, 5)[0] + 4)} cy={r2(iso(0, r, 5)[1] - 0.6)} r="0.9" className="iso-led" />
    </>
  )
}

function drawSwitch() {
  const a = 19
  const b = 10
  const h = 8
  const ports = []
  for (let i = 0; i < 8; i++) {
    const x = -a + 3 + i * 4.5
    ports.push(
      <Face key={i} className="iso-port" p={[[x, b, 5.2], [x + 3.2, b, 5.2], [x + 3.2, b, 2.2], [x, b, 2.2]]} />,
    )
  }
  return (
    <>
      <Pad a={a + 4} b={b + 5} />
      <Box x0={-a} x1={a} y0={-b} y1={b} z1={h} />
      {ports}
      <Face className="iso-led-strip" p={[[-a + 3, b, 6.6], [a - 3, b, 6.6], [a - 3, b, 6.1], [-a + 3, b, 6.1]]} />
      {/* Two pairs of arrows running opposite ways. */}
      <FlatArrow from={[-13, -6.3]} to={[13, -6.3]} z={h} w={1.4} head={4} />
      <FlatArrow from={[13, -2.1]} to={[-13, -2.1]} z={h} w={1.4} head={4} />
      <FlatArrow from={[-13, 2.1]} to={[13, 2.1]} z={h} w={1.4} head={4} />
      <FlatArrow from={[13, 6.3]} to={[-13, 6.3]} z={h} w={1.4} head={4} />
    </>
  )
}

function drawAccessPoint() {
  const r = 14
  const h = 5
  const [wx, wy] = iso(0, 0, 3)
  const wave = (side, n) => {
    const s = side
    const R = 22 + n * 5
    const ang = 0.42
    const x1 = wx + s * R * Math.cos(ang)
    const y1 = wy - R * Math.sin(ang) * 0.75
    const x2 = wx + s * R * Math.cos(ang)
    const y2 = wy + R * Math.sin(ang) * 0.75
    return (
      <path
        key={`${side}${n}`}
        d={`M${r2(x1)},${r2(y1)} A${R},${R * 0.75} 0 0 ${s > 0 ? 1 : 0} ${r2(x2)},${r2(y2)}`}
        className="iso-wave"
        style={{ opacity: 0.85 - n * 0.3 }}
      />
    )
  }
  return (
    <>
      <Pad a={18} b={18} />
      {[1, -1].flatMap((s) => [wave(s, 0), wave(s, 1)])}
      {/* Ceiling mount: plate and stem above the unit. */}
      <Cylinder r={1.6} z0={h} z1={15} kind="metal" />
      <Cylinder r={6} z0={15} z1={16.6} kind="metal" />
      <Cylinder r={r} z1={h} />
      <ellipse {...flatEllipse(0, 0, h, r - 3.5)} className="iso-dome" />
      <ellipse {...flatEllipse(0, 0, h, 3)} className="iso-mount-hole" />
      <circle cx={r2(iso(0, r, 2.6)[0])} cy={r2(iso(0, r, 2.6)[1])} r="1" className="iso-led" />
    </>
  )
}

function drawFirewall() {
  const a = 14
  const b = 8
  const h = 23
  const rows = 5
  const rh = h / rows
  const mortar = []
  for (let i = 1; i < rows; i++) {
    const z = i * rh
    mortar.push(<polyline key={`fh${i}`} points={pts([[-a, b, z], [a, b, z]])} className="iso-mortar" />)
    mortar.push(<polyline key={`sh${i}`} points={pts([[a, b, z], [a, -b, z]])} className="iso-mortar" />)
  }
  for (let i = 0; i < rows; i++) {
    const z0 = i * rh
    const z1 = z0 + rh
    const off = i % 2 ? 3.5 : 0
    for (let x = -a + 3.5 + off; x < a - 0.5; x += 7) {
      mortar.push(<polyline key={`fv${i}${x}`} points={pts([[x, b, z0], [x, b, z1]])} className="iso-mortar" />)
    }
    for (let y = b - 2 - off / 1.75; y > -b + 0.5; y -= 4.5) {
      mortar.push(<polyline key={`sv${i}${y}`} points={pts([[a, y, z0], [a, y, z1]])} className="iso-mortar" />)
    }
  }
  return (
    <>
      <Pad a={a + 4} b={b + 6} />
      <Box x0={-a} x1={a} y0={-b} y1={b} z1={h} kind="brick" />
      {mortar}
      {/* Top cap, a thin steel lid, so it reads as an appliance, not a wall. */}
      <Box x0={-a - 0.6} x1={a + 0.6} y0={-b - 0.6} y1={b + 0.6} z0={h} z1={h + 1.6} kind="metal" />
    </>
  )
}

function drawServer() {
  const a = 6.5
  const b = 13
  const h = 34
  const units = []
  for (let i = 0; i < 6; i++) {
    const z1 = h - 3 - i * 4.6
    const z0 = z1 - 3.6
    units.push(
      <g key={i}>
        <Face className="iso-bay" p={[[-a + 1.3, b, z1], [a - 1.3, b, z1], [a - 1.3, b, z0], [-a + 1.3, b, z0]]} />
        <circle cx={r2(iso(a - 2.6, b, (z0 + z1) / 2)[0])} cy={r2(iso(a - 2.6, b, (z0 + z1) / 2)[1])} r="0.7" className="iso-led" />
      </g>,
    )
  }
  return (
    <>
      <Pad a={a + 6} b={b + 3} />
      <Box x0={-a} x1={a} y0={-b} y1={b} z1={h} />
      {units}
      {/* Vent lines along the side. */}
      {[0, 1, 2].map((i) => (
        <polyline key={i} points={pts([[a, 7 - i * 2.4, 5], [a, 7 - i * 2.4, h - 5]])} className="iso-vent" />
      ))}
    </>
  )
}

function drawPc() {
  // Monitor centred left, tower behind to the right.
  const mx = -6
  const my = -1
  return (
    <>
      <Pad a={22} b={14} />
      {/* Tower first: it sits further back. */}
      <Box x0={11} x1={19} y0={-12} y1={1} z1={21} />
      <Face className="iso-bay" p={[[12.4, 1, 18.5], [17.6, 1, 18.5], [17.6, 1, 16.6], [12.4, 1, 16.6]]} />
      <circle cx={r2(iso(15, 1, 6)[0])} cy={r2(iso(15, 1, 6)[1])} r="1" className="iso-led" />
      {/* Stand: foot and neck. */}
      <Box x0={mx - 6} x1={mx + 6} y0={my - 3} y1={my + 4} z1={1.4} kind="metal" />
      <Box x0={mx - 1.3} x1={mx + 1.3} y0={my - 1.5} y1={my + 0.3} z0={1.4} z1={9} kind="metal" />
      {/* Monitor: thin panel, screen on the front. */}
      <Box x0={mx - 14} x1={mx + 14} y0={my + 0.3} y1={my + 2.3} z0={8} z1={27} />
      <Face
        className="iso-screen"
        p={[[mx - 12.6, my + 2.3, 25.6], [mx + 12.6, my + 2.3, 25.6], [mx + 12.6, my + 2.3, 10], [mx - 12.6, my + 2.3, 10]]}
      />
      <Face
        className="iso-glare"
        p={[[mx - 12.6, my + 2.3, 25.6], [mx - 4, my + 2.3, 25.6], [mx - 9, my + 2.3, 10], [mx - 12.6, my + 2.3, 10]]}
      />
    </>
  )
}

function drawPhone() {
  const a = 13
  const b = 9
  const zb = 11 // back height
  const zf = 4 // front height
  const zAt = (y) => zb + ((y + b) / (2 * b)) * (zf - zb)
  const onTop = (x, y, lift = 0) => [x, y, zAt(y) + lift]
  const keys = []
  for (let r = 0; r < 4; r++) {
    for (let c = 0; c < 3; c++) {
      const x = 0.5 + c * 3.6
      const y = 0.2 + r * 2.1
      const [sx, sy] = iso(...onTop(x, y, 0.1))
      keys.push(<ellipse key={`${r}${c}`} cx={r2(sx)} cy={r2(sy)} rx="1.15" ry="0.6" className="iso-key" />)
    }
  }
  return (
    <>
      <Pad a={a + 4} b={b + 5} />
      {/* Body: a wedge sloping down toward the front. */}
      <Face className="iso-top" p={[onTop(-a, -b), onTop(a, -b), onTop(a, b), onTop(-a, b)]} />
      <Face className="iso-front" p={[[-a, b, zf], [a, b, zf], [a, b, 0], [-a, b, 0]]} />
      <Face className="iso-side" p={[[a, -b, zb], [a, b, zf], [a, b, 0], [a, -b, 0]]} />
      {/* Screen. */}
      <Face className="iso-screen" p={[onTop(0, -7.4, 0.1), onTop(10.5, -7.4, 0.1), onTop(10.5, -1.6, 0.1), onTop(0, -1.6, 0.1)]} />
      {keys}
      {/* Handset on the left, resting in its cradle. */}
      <Face className="iso-top iso-dark" p={[onTop(-11.6, -8, 2.4), onTop(-5, -8, 2.4), onTop(-5, 8, 2.4), onTop(-11.6, 8, 2.4)]} />
      <Face className="iso-front iso-dark" p={[onTop(-11.6, 8, 2.4), onTop(-5, 8, 2.4), onTop(-5, 8, 0), onTop(-11.6, 8, 0)]} />
      <Face className="iso-side iso-dark" p={[onTop(-5, -8, 2.4), onTop(-5, 8, 2.4), onTop(-5, 8, 0), onTop(-5, -8, 0)]} />
    </>
  )
}

function drawPrinter() {
  const a = 14
  const b = 10
  const h = 13
  return (
    <>
      <Pad a={a + 4} b={b + 7} />
      {/* Paper waiting in the input tray, behind the body. */}
      <Face className="iso-paper" p={[[-8, -7.5, h + 7], [8, -7.5, h + 7], [8, -5.5, h], [-8, -5.5, h]]} />
      <Box x0={-a} x1={a} y0={-b} y1={b} z1={h} />
      {/* Paper slot over the front, and the page coming out of it. */}
      <Face className="iso-port" p={[[-9.5, b, 8.6], [9.5, b, 8.6], [9.5, b, 7.2], [-9.5, b, 7.2]]} />
      <Face className="iso-paper" p={[[-8, b, 7.5], [8, b, 7.5], [8, b + 6, 6.2], [-8, b + 6, 6.2]]} />
      {/* Control panel. */}
      <Face className="iso-screen" p={[[5, -7, h + 0.05], [11.5, -7, h + 0.05], [11.5, -2.5, h + 0.05], [5, -2.5, h + 0.05]]} />
      <circle cx={r2(iso(8, 1.5, h)[0])} cy={r2(iso(8, 1.5, h)[1])} r="0.9" className="iso-led" />
      <polyline points={pts([[-a, b, 3.5], [a, b, 3.5]])} className="iso-vent" />
    </>
  )
}

function drawGeneric(dashed = false) {
  return (
    <>
      <Pad a={15} b={15} />
      <g className={dashed ? 'iso-untagged' : undefined}>
        <Box x0={-10} x1={10} y0={-10} y1={10} z1={18} kind={dashed ? 'ghost' : 'neutral'} />
      </g>
      {!dashed && (
        <text x={r2(iso(0, 10, 9)[0] - 4.5)} y={r2(iso(0, 10, 9)[1] + 3.5)} className="iso-q">?</text>
      )}
    </>
  )
}

const DRAW = {
  router: drawRouter,
  switch: drawSwitch,
  access_point: drawAccessPoint,
  firewall: drawFirewall,
  server: drawServer,
  pc: drawPc,
  phone: drawPhone,
  printer: drawPrinter,
  other: () => drawGeneric(),
  // No role assigned yet: an outline only, so it reads as "not decided".
  untagged: () => drawGeneric(true),
}

/** The isometric picture of a device role, as an SVG `size` pixels square. */
export default function DeviceIcon({ type, size = 84, className }) {
  const draw = DRAW[type] || DRAW.untagged
  return (
    <svg className={className} viewBox={`0 0 ${BOX} ${BOX}`} width={size} height={size} aria-hidden="true">
      {draw()}
    </svg>
  )
}

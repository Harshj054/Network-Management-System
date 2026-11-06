import { useEffect, useRef } from 'react'

const SUNRISE_MS = 2200
const FRAME_MS = 1000 / 30
const BUSY_SPEED = 7

/* Seeded so the planet keeps the same lights on every visit and resize. */
function seededRandom(seed) {
  let s = seed
  return () => {
    s = (s + 0x6d2b79f5) | 0
    let t = Math.imul(s ^ (s >>> 15), 1 | s)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

function sceneGeometry(w, h) {
  const narrow = w < 900
  const R = narrow ? Math.max(w * 1.3, h) : Math.max(w * 0.85, h * 1.15)
  const cx = w * (narrow ? 0.5 : 0.34)
  const cy = h * (narrow ? 0.84 : 0.64) + R
  const a = Math.asin(Math.max(-1, Math.min(1, (w * 0.5 - cx) / R)))
  return { R, cx, cy, sx: cx + R * Math.sin(a), sy: cy - R * Math.cos(a) }
}

function makeRings(R) {
  return [
    { rx: R * 1.22, ry: R * 1.08, tilt: -0.22, speed: 0.011 },
    { rx: R * 1.12, ry: R * 1.2, tilt: 0.16, speed: -0.008 },
    { rx: R * 1.42, ry: R * 1.33, tilt: -0.08, speed: 0.006 },
  ].map((ring, i) => {
    const rand = seededRandom(i + 41)
    return { ...ring, nodes: Array.from({ length: 14 }, () => rand() * Math.PI * 2) }
  })
}

function layer(w, h, dpr) {
  const canvas = document.createElement('canvas')
  canvas.width = w * dpr
  canvas.height = h * dpr
  const ctx = canvas.getContext('2d')
  ctx.scale(dpr, dpr)
  return { canvas, ctx }
}

/* Sky, stars, the planet and its lights. Everything that never changes. */
function paintBase(w, h, dpr, { R, cx, cy, sx, sy }) {
  const { canvas, ctx } = layer(w, h, dpr)
  const rand = seededRandom(7)

  const sky = ctx.createLinearGradient(0, 0, 0, h)
  sky.addColorStop(0, '#060914')
  sky.addColorStop(1, '#0E1A33')
  ctx.fillStyle = sky
  ctx.fillRect(0, 0, w, h)

  const haze = ctx.createRadialGradient(sx, sy, 0, sx, sy, Math.max(w, h) * 0.7)
  haze.addColorStop(0, 'rgba(70,110,200,0.22)')
  haze.addColorStop(1, 'rgba(70,110,200,0)')
  ctx.fillStyle = haze
  ctx.fillRect(0, 0, w, h)

  const starCount = Math.round((w * h) / 3200)
  for (let i = 0; i < starCount; i++) {
    ctx.globalAlpha = 0.15 + rand() * rand() * 0.8
    ctx.fillStyle = rand() > 0.85 ? '#FFD2A6' : '#DCE6FF'
    const size = rand() > 0.96 ? 1.6 : 0.9
    ctx.fillRect(rand() * w, rand() * h, size, size)
  }
  ctx.globalAlpha = 1

  const body = ctx.createRadialGradient(sx, sy, 0, sx, sy, R * 1.5)
  body.addColorStop(0, '#16233F')
  body.addColorStop(0.3, '#0A1124')
  body.addColorStop(1, '#04060D')
  ctx.fillStyle = body
  ctx.beginPath()
  ctx.arc(cx, cy, R, 0, Math.PI * 2)
  ctx.fill()

  const inDisk = (x, y) => (x - cx) ** 2 + (y - cy) ** 2 < (R * 0.992) ** 2
  const hubs = []
  for (let tries = 0; hubs.length < 26 && tries < 2000; tries++) {
    const x = rand() * w
    const y = rand() * h
    if (inDisk(x, y)) hubs.push({ x, y })
  }

  // Each hub links to its nearest neighbours, so the lights read as a network.
  ctx.lineWidth = 0.6
  ctx.strokeStyle = 'rgba(255,150,90,0.2)'
  hubs.forEach((hub) => {
    hubs
      .filter((other) => other !== hub)
      .sort((p, q) => Math.hypot(p.x - hub.x, p.y - hub.y) - Math.hypot(q.x - hub.x, q.y - hub.y))
      .slice(0, 2)
      .forEach((other) => {
        ctx.beginPath()
        ctx.moveTo(hub.x, hub.y)
        ctx.quadraticCurveTo((hub.x + other.x) / 2, (hub.y + other.y) / 2 - 12, other.x, other.y)
        ctx.stroke()
      })
  })

  hubs.forEach((hub) => {
    const lights = 26 + Math.floor(rand() * 34)
    const spread = 14 + rand() * 36
    for (let i = 0; i < lights; i++) {
      const dist = spread * Math.sqrt(-2 * Math.log(1 - rand() * 0.999)) * 0.6
      const turn = rand() * Math.PI * 2
      const x = hub.x + Math.cos(turn) * dist * 1.5
      const y = hub.y + Math.sin(turn) * dist * 0.7
      if (!inDisk(x, y)) continue
      ctx.globalAlpha = 0.45 + rand() * 0.55
      ctx.fillStyle = rand() > 0.8 ? '#FFE3C4' : '#FF9A5C'
      ctx.fillRect(x, y, 1.1, 1.1)
    }
    const glow = ctx.createRadialGradient(hub.x, hub.y, 0, hub.x, hub.y, spread * 1.4)
    glow.addColorStop(0, 'rgba(255,120,60,0.1)')
    glow.addColorStop(1, 'rgba(255,120,60,0)')
    ctx.globalAlpha = 1
    ctx.fillStyle = glow
    ctx.fillRect(hub.x - spread * 2, hub.y - spread * 2, spread * 4, spread * 4)
  })

  return canvas
}

/* The atmosphere and sun, kept apart from the base so they can fade in. */
function paintLight(w, h, dpr, { R, cx, cy, sx, sy }) {
  const { canvas, ctx } = layer(w, h, dpr)
  ctx.globalCompositeOperation = 'lighter'

  const air = ctx.createRadialGradient(cx, cy, R * 0.97, cx, cy, R * 1.075)
  air.addColorStop(0, 'rgba(70,120,240,0)')
  air.addColorStop(0.28, 'rgba(111,163,255,0.5)')
  air.addColorStop(0.4, 'rgba(90,140,255,0.2)')
  air.addColorStop(1, 'rgba(70,120,240,0)')
  ctx.fillStyle = air
  ctx.fillRect(0, 0, w, h)

  const warm = ctx.createRadialGradient(sx, sy, 0, sx, sy, R * 0.4)
  warm.addColorStop(0, 'rgba(255,120,50,0.62)')
  warm.addColorStop(0.32, 'rgba(255,107,43,0.14)')
  warm.addColorStop(1, 'rgba(255,107,43,0)')
  ctx.save()
  ctx.beginPath()
  ctx.rect(0, 0, w, h)
  ctx.arc(cx, cy, R * 0.998, 0, Math.PI * 2, true)
  ctx.clip()
  ctx.fillStyle = warm
  ctx.fillRect(0, 0, w, h)
  ctx.restore()

  const edge = ctx.createLinearGradient(sx - R * 0.5, 0, sx + R * 0.5, 0)
  edge.addColorStop(0, 'rgba(255,107,43,0)')
  edge.addColorStop(0.42, 'rgba(255,150,90,0.85)')
  edge.addColorStop(0.5, 'rgba(255,240,220,1)')
  edge.addColorStop(0.58, 'rgba(255,150,90,0.85)')
  edge.addColorStop(1, 'rgba(255,107,43,0)')
  ctx.strokeStyle = edge
  ctx.lineWidth = 2
  ctx.shadowColor = '#FF6B2B'
  ctx.shadowBlur = 22
  ctx.beginPath()
  ctx.arc(cx, cy, R, 0, Math.PI * 2)
  ctx.stroke()
  ctx.shadowBlur = 0

  const sun = ctx.createRadialGradient(sx, sy, 0, sx, sy, 90)
  sun.addColorStop(0, 'rgba(255,255,250,1)')
  sun.addColorStop(0.1, 'rgba(255,220,180,0.9)')
  sun.addColorStop(0.4, 'rgba(255,130,70,0.28)')
  sun.addColorStop(1, 'rgba(255,107,43,0)')
  ctx.fillStyle = sun
  ctx.fillRect(sx - 90, sy - 90, 180, 180)

  // A long, thin lens streak along the horizon.
  ctx.save()
  ctx.translate(sx, sy)
  ctx.scale(1, 0.012)
  const streak = ctx.createRadialGradient(0, 0, 0, 0, 0, w * 0.34)
  streak.addColorStop(0, 'rgba(255,225,195,0.8)')
  streak.addColorStop(1, 'rgba(255,160,100,0)')
  ctx.fillStyle = streak
  ctx.beginPath()
  ctx.arc(0, 0, w * 0.34, 0, Math.PI * 2)
  ctx.fill()
  ctx.restore()

  return canvas
}

function paintOrbits(ctx, w, h, { R, cx, cy }, rings) {
  ctx.save()
  // Orbits pass behind the planet, so only the sky outside its disk is drawn.
  ctx.beginPath()
  ctx.rect(0, 0, w, h)
  ctx.arc(cx, cy, R, 0, Math.PI * 2, true)
  ctx.clip()

  rings.forEach((ring) => {
    ctx.strokeStyle = 'rgba(190,210,255,0.13)'
    ctx.lineWidth = 0.8
    ctx.beginPath()
    ctx.ellipse(cx, cy, ring.rx, ring.ry, ring.tilt, 0, Math.PI * 2)
    ctx.stroke()

    const direction = Math.sign(ring.speed)
    ring.nodes.forEach((angle) => {
      for (let i = 0; i < 6; i++) {
        const from = angle - direction * 0.008 * (i + 1)
        const to = angle - direction * 0.008 * i
        ctx.strokeStyle = `rgba(255,170,120,${0.5 - i * 0.08})`
        ctx.lineWidth = 1.1
        ctx.beginPath()
        ctx.ellipse(cx, cy, ring.rx, ring.ry, ring.tilt, Math.min(from, to), Math.max(from, to))
        ctx.stroke()
      }
      const ex = ring.rx * Math.cos(angle)
      const ey = ring.ry * Math.sin(angle)
      const x = cx + ex * Math.cos(ring.tilt) - ey * Math.sin(ring.tilt)
      const y = cy + ex * Math.sin(ring.tilt) + ey * Math.cos(ring.tilt)
      if (x < -4 || x > w + 4 || y < -4 || y > h + 4) return
      ctx.fillStyle = '#FFE9D6'
      ctx.beginPath()
      ctx.arc(x, y, 1.7, 0, Math.PI * 2)
      ctx.fill()
    })
  })
  ctx.restore()
}

/**
 * The view from orbit behind the sign-in page, drawn on a canvas so it needs
 * no image download. `busy` speeds up the orbiting signals during sign-in.
 */
export default function OrbitScene({ busy = false }) {
  const canvasRef = useRef(null)
  const busyRef = useRef(busy)

  useEffect(() => { busyRef.current = busy }, [busy])

  useEffect(() => {
    const canvas = canvasRef.current
    const ctx = canvas.getContext('2d')
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const dpr = Math.min(window.devicePixelRatio || 1, 2)
    const startedAt = performance.now()
    let w, h, geometry, rings, base, light
    let frame = 0
    let last = startedAt

    const compose = (now) => {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      ctx.drawImage(base, 0, 0, w, h)
      const progress = reducedMotion ? 1 : Math.min((now - startedAt) / SUNRISE_MS, 1)
      ctx.globalAlpha = 1 - (1 - progress) ** 3
      ctx.drawImage(light, 0, 0, w, h)
      ctx.globalAlpha = 1
      paintOrbits(ctx, w, h, geometry, rings)
    }

    const build = () => {
      const box = canvas.getBoundingClientRect()
      w = Math.max(1, Math.round(box.width))
      h = Math.max(1, Math.round(box.height))
      canvas.width = w * dpr
      canvas.height = h * dpr
      geometry = sceneGeometry(w, h)
      rings = makeRings(geometry.R)
      base = paintBase(w, h, dpr, geometry)
      light = paintLight(w, h, dpr, geometry)
      compose(performance.now())
    }

    const tick = (now) => {
      frame = requestAnimationFrame(tick)
      const elapsed = now - last
      if (elapsed < FRAME_MS) return
      last = now
      const seconds = Math.min(elapsed, 100) / 1000
      const boost = busyRef.current ? BUSY_SPEED : 1
      rings.forEach((ring) => {
        ring.nodes = ring.nodes.map((angle) => angle + ring.speed * boost * seconds)
      })
      compose(now)
    }

    build()
    const observer = new ResizeObserver(build)
    observer.observe(canvas)
    if (!reducedMotion) frame = requestAnimationFrame(tick)

    return () => {
      cancelAnimationFrame(frame)
      observer.disconnect()
    }
  }, [])

  return <canvas ref={canvasRef} className="login-scene" aria-hidden="true" />
}

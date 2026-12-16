import { useState, useEffect, useCallback, useRef, useMemo } from 'react'
import {
  ReactFlow, ReactFlowProvider, Background, Controls, MiniMap, Panel,
  useNodesState, useEdgesState, useReactFlow, MarkerType,
} from '@xyflow/react'
import { useNavigate } from 'react-router-dom'
import { PenLine, Network, Trash2 } from 'lucide-react'
import api from '../../api'
import { useAuth } from '../../context/AuthContext'
import { useTheme } from '../../context/ThemeContext'
import { EmptyState, Button, ConfirmDialog, useToast, friendlyError } from '../ui'
import DesignedNode from './DesignedNode'
import DevicePicker from './DevicePicker'
import SubnetDropModal from './SubnetDropModal'
import DiagnosticsModal from './DiagnosticsModal'
import ReachabilityMonitor from './ReachabilityMonitor'
import NodeHoverCard from './NodeHoverCard'
import SelectionBar from './SelectionBar'
import DesignedPanel from './DesignedPanel'
import MoreBar from './MoreBar'
import ShapeNode from './designer/ShapeNode'
import ShapeToolbar from './designer/ShapeToolbar'
import ShapeEditor from './designer/ShapeEditor'
import MapSwitcher from './designer/MapSwitcher'
import { DesignerContext } from './designer/DesignerContext'
import { DEFAULTS, isLine, revokeAssetUrls, shapeBody, toShapeNode } from './designer/shapes'
import './designer/designer.css'
import { INITIAL_VISIBLE, VISIBLE_STEP, useProgressiveGraph } from './visibility'
import { deviceTypeLabel } from './deviceTypes'
import { deviceName } from '../../utils/device'

/**
 * The designed topology — a map the user builds by hand.
 *
 * Entirely self-contained: its own data, its own ReactFlow instance, its own
 * node type. It shares nothing with the discovered view except the page it
 * lives on, which is what keeps discovery from ever disturbing it.
 *
 * Node ids are `n-<topology_node_id>`, not device ids. The canvas addresses
 * placements, not devices, which is what makes the API mapping direct.
 */

// Module scope: a nodeTypes object rebuilt during render makes React Flow
// remount every node on every keystroke.
const nodeTypes = { designed: DesignedNode, shape: ShapeNode }
const MAP_KEY = 'nms_designed_map'
const SHAPE_SAVE_DEBOUNCE = 500

const ACCENT = '#FF6B2B'
const EDGE_STYLE = {
  type: 'default',
  markerEnd: { type: MarkerType.ArrowClosed, width: 10, height: 10, color: ACCENT },
  style: { stroke: ACCENT, strokeWidth: 1.5, opacity: 0.9 },
}

// Grid geometry for a subnet drop, sized to the node itself: the silhouette
// is 84px on a 112px-wide node, with a two-line label under it. The pitch is
// unchanged from when the node was smaller, so a map placed before the
// redesign keeps its spacing and nothing collides.
const NODE_W = 112
const NODE_H = 114
const COL = 124
const ROW = 116
const CHILD_DROP = 196

const POSITION_DEBOUNCE = 600

/* Numeric order for IPv4 (10.0.0.9 before 10.0.0.10), so an arranged grid
   reads in address order. Anything else sorts after, as given. */
const ipSortKey = (ip) => {
  const p = String(ip).split('.').map(Number)
  return p.length === 4 && p.every((x) => Number.isInteger(x)) ? ((p[0] * 256 + p[1]) * 256 + p[2]) * 256 + p[3] : Infinity
}

const toNode = (n) => ({
  id: `n-${n.id}`,
  type: 'designed',
  position: { x: n.x, y: n.y },
  data: { nodeId: n.id, device: n.device },
})

const toEdge = (e) => ({
  id: `me-${e.id}`,
  source: `n-${e.source_node_id}`,
  target: `n-${e.target_node_id}`,
  sourceHandle: e.source_handle,
  targetHandle: e.target_handle,
  data: { edgeId: e.id },
  ...EDGE_STYLE,
})

function DesignedCanvasInner({ scopeIds }) {
  const navigate = useNavigate()
  const toast = useToast()
  const { user } = useAuth()
  const { theme } = useTheme()
  const isDark = theme === 'dark'
  const canEdit = ['admin', 'operator', 'auditor'].includes(user?.role)
  // A role is a property of the device itself, which only these can edit.
  const canSetRole = ['admin', 'operator'].includes(user?.role)
  // Removes only its own devices when the account is limited to groups.
  const canClear = canEdit && (!user?.restricted || user?.role === 'auditor')

  const [nodes, setNodes, onNodesChange] = useNodesState([])
  const [edges, setEdges, onEdgesChange] = useEdgesState([])
  const [devices, setDevices] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [selectedNode, setSelectedNode] = useState(null)
  // { device, tool } while a ping / trace route window is open.
  const [diagnostic, setDiagnostic] = useState(null)
  // { nodeId, anchor } while the pointer rests on a device.
  const [hover, setHover] = useState(null)
  const hoverTimer = useRef(null)
  // Active alerts per device, for the hover card. null when this account
  // cannot read alerts; the card then simply has no alerts line.
  const [alertsByDevice, setAlertsByDevice] = useState(null)
  const [selectedEdge, setSelectedEdge] = useState(null)
  const [subnetOpen, setSubnetOpen] = useState(false)
  const [confirmClear, setConfirmClear] = useState(false)
  // Multi-select: "Connect to…" waits for a click on the device they hang off.
  const [picking, setPicking] = useState(false)
  const [arrangeOnConnect, setArrangeOnConnect] = useState(false)
  const [bulkBusy, setBulkBusy] = useState(false)
  const [confirmBulkRemove, setConfirmBulkRemove] = useState(false)
  const [roleSaving, setRoleSaving] = useState(false)

  // ── Diagram builder (Task 7.1): several maps and free shapes ──────────────
  // Shapes need edit rights on the whole shared canvas, not just some groups.
  const canEditShapes = canEdit && !user?.restricted
  const canDeleteMap = ['admin', 'operator'].includes(user?.role) && !user?.restricted
  const [maps, setMaps] = useState([])
  const [mapId, setMapId] = useState(null)
  const [mapMeta, setMapMeta] = useState(null)
  const [shapeNodes, setShapeNodes, onShapeNodesChange] = useNodesState([])
  const [stencils, setStencils] = useState([])
  const [tool, setTool] = useState(null)
  const [selectedShapeId, setSelectedShapeId] = useState(null)
  const mapIdRef = useRef(null)
  const shapeDirtyRef = useRef(new Map())
  const shapeTimerRef = useRef(null)
  const shapeSaveTimers = useRef(new Map())

  // How much of the map is on screen, and the placements that are exempt from
  // that budget because the user just asked for them by name.
  const [limit, setLimit] = useState(INITIAL_VISIBLE)
  const [pinned, setPinned] = useState(() => new Set())

  const { screenToFlowPosition, setCenter, getZoom, fitView } = useReactFlow()

  /* What this view covers. Everything else keeps using the whole map, so that
     placing a device still finds a free spot and knows what is already placed. */
  const scopedNodes = useMemo(
    () => (scopeIds ? nodes.filter((n) => scopeIds.has(n.data.device.id)) : nodes),
    [nodes, scopeIds],
  )
  const scopedEdges = useMemo(() => {
    if (!scopeIds) return edges
    const ids = new Set(scopedNodes.map((n) => n.id))
    return edges.filter((e) => ids.has(e.source) && ids.has(e.target))
  }, [edges, scopedNodes, scopeIds])
  const pickableDevices = useMemo(
    () => (scopeIds ? devices.filter((d) => scopeIds.has(d.id)) : devices),
    [devices, scopeIds],
  )

  const { visibleNodes, visibleEdges } = useProgressiveGraph(scopedNodes, scopedEdges, limit, pinned)

  // Re-frame when the budget changes: the whole point of showing fewer devices
  // is the zoom level it buys, and that only arrives if the view refits. Keyed
  // on `limit` alone, so placing or dragging a device never moves the camera
  // out from under the hand doing it.
  useEffect(() => {
    if (loading) return
    const t = setTimeout(
      () => fitView({ padding: 0.12, maxZoom: 2.4, duration: 320 }),
      60,
    )
    return () => clearTimeout(t)
  }, [limit, loading, fitView, scopeIds])

  // Pending position writes, flushed on a debounce and again on unmount so a
  // drag immediately before navigating away is not lost.
  const dirtyRef = useRef(new Map())
  const timerRef = useRef(null)

  const placedDeviceIds = useMemo(
    () => new Set(nodes.map((n) => n.data.device.id)),
    [nodes],
  )

  const mapParams = useMemo(() => (mapId ? { params: { map_id: mapId } } : {}), [mapId])

  const loadMaps = useCallback(async (prefer) => {
    const res = await api.get('/topology/maps')
    setMaps(res.data)
    const stored = Number(localStorage.getItem(MAP_KEY))
    const pick = [prefer, stored].find((id) => id && res.data.some((m) => m.id === id))
      || res.data[0]?.id || null
    return pick
  }, [])

  const load = useCallback(async () => {
    if (!mapId) return
    try {
      const [mapRes, devRes] = await Promise.all([
        api.get('/topology/map', { params: { map_id: mapId } }),
        api.get('/devices'),
      ])
      setNodes(mapRes.data.nodes.map(toNode))
      setEdges(mapRes.data.edges.map(toEdge))
      setShapeNodes((mapRes.data.shapes || []).map(toShapeNode))
      setMapMeta({ id: mapRes.data.id, name: mapRes.data.name, background: mapRes.data.background || {} })
      setDevices(devRes.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Could not load your network map'))
    } finally {
      setLoading(false)
    }
  }, [mapId, setNodes, setEdges, setShapeNodes])

  useEffect(() => {
    let cancelled = false
    // loadMaps sets state only after awaiting the request.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    loadMaps()
      .then((id) => { if (!cancelled) setMapId(id) })
      .catch((err) => {
        if (cancelled) return
        setError(friendlyError(err, 'Could not load your network maps'))
        setLoading(false)
      })
    api.get('/topology/stencils').then((r) => { if (!cancelled) setStencils(r.data) }).catch(() => {})
    return () => { cancelled = true; revokeAssetUrls() }
  }, [loadMaps])

  useEffect(() => {
    mapIdRef.current = mapId
    if (mapId) localStorage.setItem(MAP_KEY, String(mapId))
  }, [mapId])

  // Fetch on mount. `load` sets state only after awaiting, so there is no
  // cascading render here; the rule cannot see past the call.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  useEffect(() => {
    let cancelled = false
    const rank = { critical: 3, warning: 2, info: 1 }
    const fetchAlerts = () => api.get('/alerts/active')
      .then((res) => {
        if (cancelled) return
        const by = new Map()
        for (const a of res.data) {
          const sev = String(a.severity || '').toLowerCase()
          const cur = by.get(a.device_id) || { count: 0, worst: 'info', latest: '', at: 0 }
          cur.count += 1
          if ((rank[sev] || 0) > (rank[cur.worst] || 0)) cur.worst = sev
          const at = new Date(a.triggered_at).getTime()
          if (at > cur.at) { cur.at = at; cur.latest = a.message }
          by.set(a.device_id, cur)
        }
        setAlertsByDevice(by)
      })
      .catch(() => { if (!cancelled) setAlertsByDevice(null) })
    fetchAlerts()
    const t = setInterval(fetchAlerts, 60_000)
    return () => { cancelled = true; clearInterval(t) }
  }, [])

  /* Hover card: a short delay before showing, so sweeping the pointer across
     the map does not flash a card per node; hidden at once on leave, and
     while dragging or panning, when it would trail behind. */
  const HOVER_DELAY = 350
  const onNodeMouseEnter = useCallback((event, node) => {
    clearTimeout(hoverTimer.current)
    const el = event.currentTarget instanceof Element
      ? event.currentTarget.closest('.react-flow__node') || event.currentTarget
      : null
    hoverTimer.current = setTimeout(() => {
      if (!el || !el.isConnected) return
      const shape = el.querySelector('.tmap-shape-wrap') || el
      setHover({ nodeId: node.id, anchor: shape.getBoundingClientRect() })
    }, HOVER_DELAY)
  }, [])
  const hideHover = useCallback(() => {
    clearTimeout(hoverTimer.current)
    setHover(null)
  }, [])
  useEffect(() => () => clearTimeout(hoverTimer.current), [])

  const linkCounts = useMemo(() => {
    const m = new Map()
    for (const e of edges) {
      m.set(e.source, (m.get(e.source) || 0) + 1)
      m.set(e.target, (m.get(e.target) || 0) + 1)
    }
    return m
  }, [edges])
  const hoverNode = hover ? nodes.find((n) => n.id === hover.nodeId) : null

  // ── Position persistence ──────────────────────────────────────────────────
  const flushPositions = useCallback(async () => {
    const pending = dirtyRef.current
    if (pending.size === 0) return
    const positions = [...pending.entries()].map(([id, p]) => ({ id, x: p.x, y: p.y }))
    dirtyRef.current = new Map()
    try {
      await api.put('/topology/map/positions', { positions }, { params: { map_id: mapIdRef.current } })
    } catch {
      // A lost position is cosmetic and self-corrects on the next drag; a
      // toast on every transient failure would be worse than the symptom.
    }
  }, [])

  useEffect(() => () => {
    if (timerRef.current) clearTimeout(timerRef.current)
    flushPositions()
  }, [flushPositions])

  /* React Flow hands over every node that moved: dragging one of several
     selected devices moves the whole group, and all of them must be saved,
     not only the one under the pointer. */
  // ── Shapes ────────────────────────────────────────────────────────────────
  const flushShapes = useCallback(async () => {
    const pending = shapeDirtyRef.current
    const id = mapIdRef.current
    if (pending.size === 0 || !id) return
    shapeDirtyRef.current = new Map()
    try {
      await api.put(`/topology/maps/${id}/shapes`, { shapes: [...pending.values()] })
    } catch {
      // Cosmetic, like a lost device position: the next move saves again.
    }
  }, [])

  useEffect(() => () => {
    if (shapeTimerRef.current) clearTimeout(shapeTimerRef.current)
    flushShapes()
  }, [flushShapes])

  /** Replace a shape in place (keeping it selected) and queue its geometry. */
  const putShapeGeometry = useCallback((shape) => {
    setShapeNodes((ns) => ns.map((n) => (
      n.data.shape.id === shape.id ? { ...toShapeNode(shape), selected: n.selected } : n
    )))
    shapeDirtyRef.current.set(shape.id, {
      id: shape.id, x: shape.x, y: shape.y, w: shape.w, h: shape.h,
      rotation: shape.rotation || 0, z: shape.z || 0, points: shape.points || null,
    })
    if (shapeTimerRef.current) clearTimeout(shapeTimerRef.current)
    shapeTimerRef.current = setTimeout(flushShapes, SHAPE_SAVE_DEBOUNCE)
  }, [setShapeNodes, flushShapes])

  const shapeById = useCallback(
    (id) => shapeNodes.find((n) => n.data.shape.id === id)?.data.shape,
    [shapeNodes],
  )

  const onResizeEnd = useCallback((id, p) => {
    const s = shapeById(id)
    if (!s) return
    putShapeGeometry({ ...s, x: p.x, y: p.y, w: p.width, h: p.height })
  }, [shapeById, putShapeGeometry])

  const onLinePoints = useCallback((id, points) => {
    const s = shapeById(id)
    if (!s) return
    putShapeGeometry({ ...s, points, x: points[0][0], y: points[0][1] })
  }, [shapeById, putShapeGeometry])

  /** Style and text: applied at once, saved per shape after a pause. */
  const updateShape = useCallback((shape) => {
    setShapeNodes((ns) => ns.map((n) => (
      n.data.shape.id === shape.id ? { ...toShapeNode(shape), selected: n.selected } : n
    )))
    const timers = shapeSaveTimers.current
    clearTimeout(timers.get(shape.id))
    timers.set(shape.id, setTimeout(async () => {
      timers.delete(shape.id)
      try {
        await api.put(`/topology/maps/${shape.map_id}/shapes/${shape.id}`, shapeBody(shape))
      } catch (err) {
        toast.error('Could not save that shape', friendlyError(err, 'Please try again.'))
      }
    }, SHAPE_SAVE_DEBOUNCE))
  }, [setShapeNodes, toast])

  const deleteShape = useCallback(async (shape) => {
    try {
      await api.delete(`/topology/maps/${shape.map_id}/shapes/${shape.id}`)
      setShapeNodes((ns) => ns.filter((n) => n.data.shape.id !== shape.id))
      setSelectedShapeId(null)
    } catch (err) {
      toast.error('Could not delete that shape', friendlyError(err, 'Please try again.'))
    }
  }, [setShapeNodes, toast])

  const placeShape = useCallback(async (event) => {
    if (!tool || !mapId) return
    const at = screenToFlowPosition({ x: event.clientX, y: event.clientY })
    const def = DEFAULTS[tool.kind]
    const w = tool.w || def.w
    const h = tool.h || def.h
    const x = Math.round(at.x - (isLine(tool.kind) ? 0 : w / 2))
    const y = Math.round(at.y - (isLine(tool.kind) ? 0 : h / 2))
    const body = {
      kind: tool.kind, x, y, w, h, rotation: 0,
      z: Math.max(0, ...shapeNodes.map((n) => n.data.shape.z || 0)) + 1,
      text: def.text || null, style: def.style,
      points: isLine(tool.kind) ? [[x, y], [x + w, y]] : null,
      asset_id: tool.asset_id ?? null, stencil: tool.stencil || null,
    }
    setTool(null)
    try {
      const res = await api.post(`/topology/maps/${mapId}/shapes`, body)
      setShapeNodes((ns) => [...ns.map((n) => (n.selected ? { ...n, selected: false } : n)),
        { ...toShapeNode(res.data), selected: true }])
      setSelectedShapeId(res.data.id)
      setSelectedNode(null); setSelectedEdge(null)
    } catch (err) {
      toast.error('Could not add that shape', friendlyError(err, 'Please try again.'))
    }
  }, [tool, mapId, screenToFlowPosition, shapeNodes, setShapeNodes, toast])

  const switchMap = useCallback(async (id) => {
    if (id === mapId) return
    if (timerRef.current) clearTimeout(timerRef.current)
    if (shapeTimerRef.current) clearTimeout(shapeTimerRef.current)
    await Promise.all([flushPositions(), flushShapes()])
    setSelectedNode(null); setSelectedEdge(null); setSelectedShapeId(null); setTool(null)
    setPinned(new Set()); setLimit(INITIAL_VISIBLE)
    setLoading(true)
    setMapId(id)
  }, [mapId, flushPositions, flushShapes])

  const mapsChanged = useCallback(async (prefer) => {
    const id = await loadMaps(prefer || mapId)
    if (id !== mapId) await switchMap(id)
    else load()
  }, [loadMaps, mapId, switchMap, load])

  const designer = useMemo(() => ({
    canEdit: canEditShapes,
    stencils: new Map(stencils.map((s) => [s.key, s])),
    onResizeEnd,
    onLinePoints,
  }), [canEditShapes, stencils, onResizeEnd, onLinePoints])

  const onNodeDragStop = useCallback((_e, node, moved) => {
    if (!canEdit) return
    let devicesMoved = false
    for (const n of (moved && moved.length ? moved : [node])) {
      if (n.type === 'shape') {
        if (!canEditShapes) continue
        const s = n.data.shape
        if (isLine(s.kind) && s.points) {
          const before = toShapeNode(s).position
          const dx = n.position.x - before.x
          const dy = n.position.y - before.y
          const points = s.points.map((p) => [Math.round(p[0] + dx), Math.round(p[1] + dy)])
          putShapeGeometry({ ...s, points, x: points[0][0], y: points[0][1] })
        } else {
          putShapeGeometry({ ...s, x: Math.round(n.position.x), y: Math.round(n.position.y) })
        }
        continue
      }
      dirtyRef.current.set(n.data.nodeId, n.position)
      devicesMoved = true
    }
    if (!devicesMoved) return
    if (timerRef.current) clearTimeout(timerRef.current)
    timerRef.current = setTimeout(flushPositions, POSITION_DEBOUNCE)
  }, [canEdit, canEditShapes, flushPositions, putShapeGeometry])

  /* Device and shape nodes live in separate state, so each change goes to
     the list that owns it; all device logic above is untouched by shapes. */
  const onAnyNodesChange = useCallback((changes) => {
    const shapeChanges = []
    const deviceChanges = []
    for (const c of changes) (String(c.id).startsWith('s-') ? shapeChanges : deviceChanges).push(c)
    if (shapeChanges.length) onShapeNodesChange(shapeChanges)
    if (deviceChanges.length) onNodesChange(deviceChanges)
  }, [onNodesChange, onShapeNodesChange])

  // ── Placing ───────────────────────────────────────────────────────────────
  /** Viewport centre, nudged off any node already sitting there. */
  const freeSpot = useCallback(() => {
    const el = document.querySelector('.tmap-flow')
    const rect = el?.getBoundingClientRect()
    const base = rect
      ? screenToFlowPosition({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 })
      : { x: 0, y: 0 }

    let { x, y } = base
    for (let i = 0; i < 40; i += 1) {
      const clash = nodes.some(
        (n) => Math.abs(n.position.x - x) < NODE_W && Math.abs(n.position.y - y) < NODE_H,
      )
      if (!clash) break
      x += COL
      y += 26
    }
    return { x, y }
  }, [nodes, screenToFlowPosition])

  const placeDevice = useCallback(async (device) => {
    const { x, y } = freeSpot()
    try {
      const res = await api.post('/topology/map/nodes', {
        nodes: [{ device_id: device.id, x, y }],
      }, mapParams)
      const created = res.data.created.map(toNode)
      if (created.length === 0) {
        toast.info('That device is already on the canvas')
        return
      }
      setNodes((ns) => [...ns, ...created])
      setPinned((p) => {
        const next = new Set(p)
        for (const n of created) next.add(n.id)
        return next
      })
    } catch (err) {
      toast.error('Could not place that device', friendlyError(err, 'Please try again.'))
    }
  }, [freeSpot, setNodes, toast, mapParams])

  const revealDevice = useCallback((deviceId) => {
    const node = nodes.find((n) => n.data.device.id === deviceId)
    if (!node) return
    // Searching for a device that the budget is holding back has to show it,
    // or the camera pans to an empty patch of canvas.
    setPinned((p) => (p.has(node.id) ? p : new Set(p).add(node.id)))
    setCenter(node.position.x + NODE_W / 2, node.position.y + NODE_H / 2, {
      zoom: Math.max(getZoom(), 1),
      duration: 400,
    })
    setSelectedNode(node)
    setSelectedEdge(null)
  }, [nodes, setCenter, getZoom])

  /** Subnet drop: one request for the placements, one for the parent links. */
  const placeSubnet = useCallback(async (fresh, parentNodeId) => {
    const parent = parentNodeId ? nodes.find((n) => n.data.nodeId === parentNodeId) : null
    const origin = parent
      ? { x: parent.position.x, y: parent.position.y + CHILD_DROP }
      : freeSpot()

    const cols = Math.max(1, Math.min(8, Math.ceil(Math.sqrt(fresh.length))))
    const startX = origin.x - ((cols - 1) * COL) / 2

    const payload = fresh.map((d, i) => ({
      device_id: d.id,
      x: startX + (i % cols) * COL,
      y: origin.y + Math.floor(i / cols) * ROW,
    }))

    const res = await api.post('/topology/map/nodes', {
      nodes: payload,
      parent_node_id: parentNodeId || null,
    }, mapParams)

    const created = res.data.created.map(toNode)
    setNodes((ns) => [...ns, ...created])
    setPinned((p) => {
      const next = new Set(p)
      for (const n of created) next.add(n.id)
      return next
    })
    if (res.data.edges_created > 0) {
      const mapRes = await api.get('/topology/map', mapParams)
      setEdges(mapRes.data.edges.map(toEdge))
    }

    const skipped = res.data.skipped_device_ids.length
    toast.success(
      `Placed ${created.length} device${created.length === 1 ? '' : 's'}`,
      skipped ? `${skipped} already on the canvas.` : undefined,
    )
  }, [nodes, freeSpot, setNodes, setEdges, toast, mapParams])

  // ── Links ─────────────────────────────────────────────────────────────────
  const isValidConnection = useCallback((c) => {
    if (c.source === c.target) return false
    return !edges.some(
      (e) => (e.source === c.source && e.target === c.target)
        || (e.source === c.target && e.target === c.source),
    )
  }, [edges])

  const onConnect = useCallback(async (params) => {
    const src = nodes.find((n) => n.id === params.source)
    const tgt = nodes.find((n) => n.id === params.target)
    if (!src || !tgt) return
    try {
      const res = await api.post('/topology/map/edges', {
        source_node_id: src.data.nodeId,
        target_node_id: tgt.data.nodeId,
        source_handle: params.sourceHandle || null,
        target_handle: params.targetHandle || null,
      }, mapParams)
      setEdges((es) => [...es, toEdge(res.data)])
    } catch (err) {
      toast.error('Could not create that link', friendlyError(err, 'Please try again.'))
    }
  }, [nodes, setEdges, toast, mapParams])

  const removeEdge = useCallback(async () => {
    const id = selectedEdge?.data?.edgeId
    if (!id) return
    try {
      await api.delete(`/topology/map/edges/${id}`)
      setEdges((es) => es.filter((e) => e.data?.edgeId !== id))
      setSelectedEdge(null)
    } catch (err) {
      toast.error('Could not remove that link', friendlyError(err, 'Please try again.'))
    }
  }, [selectedEdge, setEdges, toast])

  const removeNode = useCallback(async (node) => {
    const id = node.data.nodeId
    try {
      await api.delete(`/topology/map/nodes/${id}`)
      setNodes((ns) => ns.filter((n) => n.data.nodeId !== id))
      setEdges((es) => es.filter((e) => e.source !== node.id && e.target !== node.id))
      setSelectedNode(null)
    } catch (err) {
      toast.error('Could not remove that device', friendlyError(err, 'Please try again.'))
    }
  }, [setNodes, setEdges, toast])

  const clearCanvas = useCallback(async () => {
    try {
      await api.delete('/topology/map/nodes', mapParams)
      setNodes([]); setEdges([]); setSelectedNode(null); setSelectedEdge(null)
      setConfirmClear(false)
    } catch (err) {
      toast.error('Could not clear the canvas', friendlyError(err, 'Please try again.'))
    }
  }, [setNodes, setEdges, toast, mapParams])

  // ── Role ──────────────────────────────────────────────────────────────────
  const setRole = useCallback(async (node, role) => {
    setRoleSaving(true)
    try {
      const res = await api.put(`/devices/${node.data.device.id}`, { device_type: role })
      const updated = res.data
      setNodes((ns) => ns.map((n) => (
        n.data.device.id === updated.id
          ? { ...n, data: { ...n.data, device: updated } }
          : n
      )))
      setDevices((ds) => ds.map((d) => (d.id === updated.id ? updated : d)))
      setSelectedNode((s) => (
        s && s.data.device.id === updated.id
          ? { ...s, data: { ...s.data, device: updated } }
          : s
      ))
    } catch (err) {
      toast.error('Could not update the role', friendlyError(err, 'Please try again.'))
    } finally {
      setRoleSaving(false)
    }
  }, [setNodes, toast])

  // ── Several devices at once ───────────────────────────────────────────────
  const selectedNodes = useMemo(() => nodes.filter((n) => n.selected), [nodes])
  const multi = selectedNodes.length >= 2

  const clearSelection = useCallback(() => {
    setPicking(false)
    setNodes((ns) => (ns.some((n) => n.selected) ? ns.map((n) => (n.selected ? { ...n, selected: false } : n)) : ns))
  }, [setNodes])

  /** Lay `group` out in a tidy grid with its top centre at `origin`; saved.
      The grid moves down a row at a time until it covers no other device,
      so arranging never stacks devices on top of ones already there. */
  const arrangeGrid = useCallback((group, origin) => {
    const sorted = [...group].sort((a, b) => ipSortKey(a.data.device.ip_address) - ipSortKey(b.data.device.ip_address))
    const cols = Math.max(1, Math.min(8, Math.ceil(Math.sqrt(sorted.length))))
    const startX = origin.x - ((cols - 1) * COL) / 2
    const inGroup = new Set(sorted.map((n) => n.id))
    const others = nodes.filter((n) => !inGroup.has(n.id))
    const layout = (top) => sorted.map((n, i) => [n.id, {
      x: startX + (i % cols) * COL,
      y: top + Math.floor(i / cols) * ROW,
    }])
    let cells = layout(origin.y)
    for (let tries = 0; tries < 40; tries += 1) {
      const clash = cells.some(([, c]) => others.some(
        (o) => Math.abs(o.position.x - c.x) < NODE_W && Math.abs(o.position.y - c.y) < NODE_H,
      ))
      if (!clash) break
      cells = layout(origin.y + (tries + 1) * ROW)
    }
    const placed = new Map(cells)
    setNodes((ns) => ns.map((n) => (placed.has(n.id) ? { ...n, position: placed.get(n.id) } : n)))
    for (const n of sorted) dirtyRef.current.set(n.data.nodeId, placed.get(n.id))
    if (timerRef.current) clearTimeout(timerRef.current)
    timerRef.current = setTimeout(flushPositions, 50)
  }, [nodes, setNodes, flushPositions])

  /** Arrange the selection where it already is: a grid from its top-left. */
  const arrangeSelection = useCallback(() => {
    if (selectedNodes.length < 2) return
    const minX = Math.min(...selectedNodes.map((n) => n.position.x))
    const minY = Math.min(...selectedNodes.map((n) => n.position.y))
    const cols = Math.max(1, Math.min(8, Math.ceil(Math.sqrt(selectedNodes.length))))
    arrangeGrid(selectedNodes, { x: minX + ((cols - 1) * COL) / 2, y: minY })
  }, [selectedNodes, arrangeGrid])

  const connectTo = useCallback(async (hub) => {
    const group = selectedNodes.filter((n) => n.id !== hub.id)
    setPicking(false)
    if (group.length === 0) return
    setBulkBusy(true)
    try {
      const res = await api.post('/topology/map/edges/fan-out', {
        hub_node_id: hub.data.nodeId,
        node_ids: group.map((n) => n.data.nodeId),
      }, mapParams)
      const created = res.data.created.map(toEdge)
      setEdges((es) => [...es, ...created])
      if (arrangeOnConnect) {
        arrangeGrid(group, { x: hub.position.x, y: hub.position.y + CHILD_DROP })
      }
      const name = deviceName(hub.data.device)
      const skipped = res.data.skipped
      toast.success(
        `Connected ${created.length} device${created.length === 1 ? '' : 's'} to ${name}`,
        skipped ? `${skipped} ${skipped === 1 ? 'was' : 'were'} already linked to it.` : undefined,
      )
    } catch (err) {
      toast.error('Could not connect these devices', friendlyError(err, 'Please try again.'))
    } finally {
      setBulkBusy(false)
    }
  }, [selectedNodes, arrangeOnConnect, arrangeGrid, setEdges, toast, mapParams])

  const setRoleMany = useCallback(async (role) => {
    const ids = [...new Set(selectedNodes.map((n) => n.data.device.id))]
    setBulkBusy(true)
    try {
      const res = await api.post('/devices/bulk-type', { device_ids: ids, device_type: role })
      const byId = new Map(res.data.map((d) => [d.id, d]))
      setNodes((ns) => ns.map((n) => (
        byId.has(n.data.device.id) ? { ...n, data: { ...n.data, device: byId.get(n.data.device.id) } } : n
      )))
      setDevices((ds) => ds.map((d) => byId.get(d.id) || d))
      toast.success(`${ids.length} devices set to ${role ? deviceTypeLabel(role) : 'Untagged'}`)
    } catch (err) {
      toast.error('Could not change the role', friendlyError(err, 'Please try again.'))
    } finally {
      setBulkBusy(false)
    }
  }, [selectedNodes, setNodes, toast])

  const removeMany = useCallback(async () => {
    const group = selectedNodes
    setBulkBusy(true)
    const gone = new Set()
    try {
      // A few at a time: one request per node, the same as removing one.
      for (let i = 0; i < group.length; i += 8) {
        await Promise.all(group.slice(i, i + 8).map((n) => api.delete(`/topology/map/nodes/${n.data.nodeId}`)
          .then(() => gone.add(n.id))))
      }
      toast.success(`Removed ${gone.size} devices from the map`, 'They are still in inventory.')
    } catch (err) {
      toast.error('Could not remove all of them', `${gone.size} of ${group.length} were removed. ${friendlyError(err, '')}`)
    } finally {
      setNodes((ns) => ns.filter((n) => !gone.has(n.id)))
      setEdges((es) => es.filter((e) => !gone.has(e.source) && !gone.has(e.target)))
      setSelectedNode(null)
      setConfirmBulkRemove(false)
      setBulkBusy(false)
    }
  }, [selectedNodes, setNodes, setEdges, toast])

  // Esc cancels picking first, then clears the selection.
  useEffect(() => {
    if (!picking && !multi) return undefined
    const onKey = (e) => {
      if (e.key !== 'Escape' || document.querySelector('[role="dialog"]')) return
      if (picking) setPicking(false)
      else clearSelection()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [picking, multi, clearSelection])

  // ── Render ────────────────────────────────────────────────────────────────
  const panelNodes = useMemo(
    () => nodes.map((n) => ({ id: n.data.nodeId, device: n.data.device })),
    [nodes],
  )

  const selectedShape = selectedShapeId ? shapeById(selectedShapeId) : null
  const background = mapMeta?.background || {}
  const flowNodes = shapeNodes.length ? [...shapeNodes, ...visibleNodes] : visibleNodes

  if (loading) {
    return <div className="tmap-loading ui-help">Loading your network map…</div>
  }

  return (
    <>
      <div className="tmap-toolbar">
        {maps.length > 0 && (
          <MapSwitcher
            maps={maps}
            mapId={mapId}
            onSelect={switchMap}
            onChanged={mapsChanged}
            onImported={mapsChanged}
            canEdit={canEditShapes}
            canDelete={canDeleteMap}
          />
        )}
        {canEditShapes && (
          <ShapeToolbar tool={tool} onTool={setTool} stencils={stencils} canDeleteAsset />
        )}
        {canEdit && (
          <>
            <DevicePicker
              devices={pickableDevices}
              placedDeviceIds={placedDeviceIds}
              onPlace={placeDevice}
              onReveal={revealDevice}
            />
            {/* Could place devices outside the group being viewed. */}
            {!scopeIds && (
              <Button size="sm" variant="secondary" icon={Network} onClick={() => setSubnetOpen(true)}>
                Add subnet
              </Button>
            )}
          </>
        )}

        <span className="ui-meta tmap-toolbar-stats">
          {scopedNodes.length} placed · {scopedEdges.length} link{scopedEdges.length === 1 ? '' : 's'}
        </span>

        {/* Clear empties the whole map, so it is only offered on the unfiltered view. */}
        {canClear && !scopeIds && nodes.length > 0 && (
          <Button
            size="sm"
            variant="ghost"
            icon={Trash2}
            className="ml-auto"
            onClick={() => setConfirmClear(true)}
          >
            Clear
          </Button>
        )}
      </div>

      <div
        className={`card-glass tmap-flow${picking ? ' is-picking' : ''}${tool ? ' dz-placing' : ''}`}
        style={{ flex: 1, minHeight: 0, overflow: 'hidden', ...(background.color ? { background: background.color } : {}) }}
      >
        {error ? (
          <EmptyState icon={PenLine} title="Could not load your network map" description={error} />
        ) : scopeIds && scopedNodes.length === 0 ? (
          <EmptyState
            icon={PenLine}
            title="No devices from this group are on the map"
            description={canEdit
              ? 'Search a device above to place it, or choose All groups to see the whole map.'
              : 'Choose All groups to see the whole map.'}
          />
        ) : nodes.length === 0 && shapeNodes.length === 0 && !canEditShapes ? (
          <EmptyState
            icon={PenLine}
            title="Nothing on the canvas yet"
            description={canEdit
              ? 'Search a device by IP above to place it, then drag between nodes to link them. Add subnet places a whole range at once.'
              : 'Nobody has built this diagram yet. Ask an operator to add devices.'}
          />
        ) : (
          <DesignerContext.Provider value={designer}>
          <ReactFlow
            nodes={flowNodes}
            edges={visibleEdges}
            onNodesChange={onAnyNodesChange}
            onEdgesChange={onEdgesChange}
            onNodeDragStop={onNodeDragStop}
            onConnect={canEdit ? onConnect : undefined}
            isValidConnection={isValidConnection}
            onNodeClick={(_e, n) => {
              if (n.type === 'shape') {
                if (picking) return
                setSelectedShapeId(n.data.shape.id); setSelectedNode(null); setSelectedEdge(null)
                return
              }
              if (picking) { connectTo(n); return }
              setSelectedNode(n); setSelectedEdge(null); setSelectedShapeId(null)
            }}
            // Ctrl-click (⌘ on a Mac) adds to the selection; Shift-drag draws a box.
            multiSelectionKeyCode={['Control', 'Meta']}
            selectionKeyCode="Shift"
            onNodeMouseEnter={onNodeMouseEnter}
            onNodeMouseLeave={hideHover}
            onNodeDragStart={hideHover}
            onMoveStart={hideHover}
            onEdgeClick={(_e, e) => { setSelectedEdge(e); setSelectedNode(null); setSelectedShapeId(null) }}
            onPaneClick={(e) => {
              if (tool) { placeShape(e); return }
              setSelectedNode(null); setSelectedEdge(null); setSelectedShapeId(null)
            }}
            nodeTypes={nodeTypes}
            fitView
            fitViewOptions={{ padding: 0.12, maxZoom: 2.4 }}
            // React Flow's 0.5 floor is above the zoom a few hundred nodes
            // need, so "fit" would silently crop instead of fitting. The
            // budget decides how large a node is; the floor only has to stay
            // out of the way when the user asks for everything.
            minZoom={0.08}
            connectionLineStyle={{ stroke: ACCENT, strokeWidth: 2 }}
            proOptions={{ hideAttribution: true }}
            // Dragging is the whole point here, so unlike the discovered view
            // it is never gated on node count.
            nodesDraggable={canEdit}
            nodesConnectable={canEdit && visibleNodes.length <= 400}
            // Frozen while choosing the device to connect to, so that click
            // picks a target instead of replacing the selection.
            elementsSelectable={!picking}
            onlyRenderVisibleElements={visibleNodes.length > 250}
            deleteKeyCode={null}
          >
            {background.grid !== false && (
              <Background
                gap={24}
                size={1}
                color={isDark ? 'rgba(255,255,255,0.04)' : 'rgba(0,0,0,0.06)'}
              />
            )}
            {nodes.length === 0 && shapeNodes.length === 0 && (
              <div className="dz-hint">
                <p className="ui-help m-0">
                  {tool
                    ? 'Click anywhere to place it.'
                    : 'Search a device by IP above to place it, or pick a shape, stencil or image from the toolbar and click the canvas.'}
                </p>
              </div>
            )}
            {/* A row in the corner, with the minimap stacked above it: both
                default to bottom-right, where the minimap covered the buttons. */}
            <Controls
              position="bottom-right"
              orientation="horizontal"
              style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 8, overflow: 'hidden' }}
            />
            {visibleNodes.length <= 300 && (
              <MiniMap
                pannable
                zoomable
                nodeStrokeWidth={2}
                nodeBorderRadius={4}
                nodeColor={() => ACCENT}
                maskColor={isDark ? 'rgba(0,0,0,.6)' : 'rgba(0,0,0,.08)'}
                style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 8, marginBottom: 58 }}
              />
            )}
            {multi && (
              <Panel position="top-center">
                <SelectionBar
                  count={selectedNodes.length}
                  canEdit={canEdit}
                  canSetRole={canSetRole}
                  busy={bulkBusy}
                  picking={picking}
                  arrangeOnConnect={arrangeOnConnect}
                  onArrangeOnConnect={setArrangeOnConnect}
                  onStartConnect={() => setPicking(true)}
                  onCancelConnect={() => setPicking(false)}
                  onSetRole={setRoleMany}
                  onArrange={arrangeSelection}
                  onRemove={() => setConfirmBulkRemove(true)}
                  onClear={clearSelection}
                />
              </Panel>
            )}
            {!multi && selectedShape && !selectedNode && !selectedEdge && (
              <Panel position="bottom-left">
                <ShapeEditor
                  key={selectedShape.id}
                  shape={selectedShape}
                  canEdit={canEditShapes}
                  onChange={updateShape}
                  onDelete={() => deleteShape(selectedShape)}
                  onRaise={() => putShapeGeometry({ ...selectedShape, z: (selectedShape.z || 0) + 1 })}
                  onLower={() => putShapeGeometry({ ...selectedShape, z: (selectedShape.z || 0) - 1 })}
                />
              </Panel>
            )}
            {!multi && (selectedNode || selectedEdge) && (
              <Panel position="bottom-left">
                <DesignedPanel
                  node={selectedNode}
                  edge={selectedEdge}
                  canEdit={canEdit}
                  roleSaving={roleSaving}
                  onSetRole={setRole}
                  onRemoveNode={removeNode}
                  onRemoveEdge={removeEdge}
                  onOpenDevice={(id) => navigate(`/inventory/${id}`)}
                  onDiagnose={(device, tool) => setDiagnostic({ device, tool })}
                />
              </Panel>
            )}
          </ReactFlow>
          </DesignerContext.Provider>
        )}
      </div>

      {!error && scopedNodes.length > 0 && (
        <MoreBar
          shown={visibleNodes.length}
          total={scopedNodes.length}
          links={visibleEdges.length}
          step={VISIBLE_STEP}
          onMore={() => setLimit((l) => Math.max(l, visibleNodes.length) + VISIBLE_STEP)}
          onAll={() => setLimit(scopedNodes.length)}
          onLess={() => { setLimit(INITIAL_VISIBLE); setPinned(new Set()) }}
        />
      )}

      {hoverNode && !diagnostic && (
        <NodeHoverCard
          key={hoverNode.id}
          device={hoverNode.data.device}
          anchor={hover.anchor}
          links={linkCounts.get(hoverNode.id) || 0}
          alerts={alertsByDevice?.get(hoverNode.data.device.id) || null}
        />
      )}

      {diagnostic && diagnostic.tool === 'monitor' && (
        <ReachabilityMonitor
          key={`${diagnostic.device.id}-monitor`}
          device={diagnostic.device}
          onClose={() => setDiagnostic(null)}
        />
      )}

      {diagnostic && diagnostic.tool !== 'monitor' && (
        <DiagnosticsModal
          // A fresh window per run: switching device or tool starts over.
          key={`${diagnostic.device.id}-${diagnostic.tool}`}
          device={diagnostic.device}
          tool={diagnostic.tool}
          onClose={() => setDiagnostic(null)}
        />
      )}

      {subnetOpen && (
        <SubnetDropModal
          open
          onClose={() => setSubnetOpen(false)}
          nodes={panelNodes}
          placedDeviceIds={placedDeviceIds}
          onPlace={placeSubnet}
        />
      )}

      <ConfirmDialog
        open={confirmBulkRemove}
        onClose={() => { if (!bulkBusy) setConfirmBulkRemove(false) }}
        onConfirm={removeMany}
        loading={bulkBusy}
        title={`Remove ${selectedNodes.length} devices from the map?`}
        message="Takes them and their links off this diagram. The devices themselves stay in inventory."
        confirmLabel={`Remove ${selectedNodes.length} devices`}
        tone="danger"
      />

      <ConfirmDialog
        open={confirmClear}
        onClose={() => setConfirmClear(false)}
        onConfirm={clearCanvas}
        title="Clear the canvas?"
        message={user?.restricted
          ? 'Removes the devices you can see, and their links, from this diagram. The devices themselves stay in inventory.'
          : 'Removes every device and link from this diagram. The devices themselves stay in inventory.'}
        confirmLabel="Clear canvas"
        tone="danger"
      />
    </>
  )
}

export default function DesignedCanvas({ scopeIds = null }) {
  return (
    <ReactFlowProvider>
      <DesignedCanvasInner scopeIds={scopeIds} />
    </ReactFlowProvider>
  )
}

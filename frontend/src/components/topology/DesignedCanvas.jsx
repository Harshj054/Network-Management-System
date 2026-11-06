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
import DesignedPanel from './DesignedPanel'
import MoreBar from './MoreBar'
import { INITIAL_VISIBLE, VISIBLE_STEP, useProgressiveGraph } from './visibility'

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
const nodeTypes = { designed: DesignedNode }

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
  // Removes only its own devices when the account is limited to groups.
  const canClear = canEdit && (!user?.restricted || user?.role === 'auditor')

  const [nodes, setNodes, onNodesChange] = useNodesState([])
  const [edges, setEdges, onEdgesChange] = useEdgesState([])
  const [devices, setDevices] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [selectedNode, setSelectedNode] = useState(null)
  const [selectedEdge, setSelectedEdge] = useState(null)
  const [subnetOpen, setSubnetOpen] = useState(false)
  const [confirmClear, setConfirmClear] = useState(false)
  const [roleSaving, setRoleSaving] = useState(false)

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

  const load = useCallback(async () => {
    try {
      const [mapRes, devRes] = await Promise.all([
        api.get('/topology/map'),
        api.get('/devices'),
      ])
      setNodes(mapRes.data.nodes.map(toNode))
      setEdges(mapRes.data.edges.map(toEdge))
      setDevices(devRes.data)
      setError(null)
    } catch (err) {
      setError(friendlyError(err, 'Could not load your network map'))
    } finally {
      setLoading(false)
    }
  }, [setNodes, setEdges])

  // Fetch on mount. `load` sets state only after awaiting, so there is no
  // cascading render here; the rule cannot see past the call.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { load() }, [load])

  // ── Position persistence ──────────────────────────────────────────────────
  const flushPositions = useCallback(async () => {
    const pending = dirtyRef.current
    if (pending.size === 0) return
    const positions = [...pending.entries()].map(([id, p]) => ({ id, x: p.x, y: p.y }))
    dirtyRef.current = new Map()
    try {
      await api.put('/topology/map/positions', { positions })
    } catch {
      // A lost position is cosmetic and self-corrects on the next drag; a
      // toast on every transient failure would be worse than the symptom.
    }
  }, [])

  useEffect(() => () => {
    if (timerRef.current) clearTimeout(timerRef.current)
    flushPositions()
  }, [flushPositions])

  const onNodeDragStop = useCallback((_e, node) => {
    if (!canEdit) return
    dirtyRef.current.set(node.data.nodeId, node.position)
    if (timerRef.current) clearTimeout(timerRef.current)
    timerRef.current = setTimeout(flushPositions, POSITION_DEBOUNCE)
  }, [canEdit, flushPositions])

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
      })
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
  }, [freeSpot, setNodes, toast])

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
    })

    const created = res.data.created.map(toNode)
    setNodes((ns) => [...ns, ...created])
    setPinned((p) => {
      const next = new Set(p)
      for (const n of created) next.add(n.id)
      return next
    })
    if (res.data.edges_created > 0) {
      const mapRes = await api.get('/topology/map')
      setEdges(mapRes.data.edges.map(toEdge))
    }

    const skipped = res.data.skipped_device_ids.length
    toast.success(
      `Placed ${created.length} device${created.length === 1 ? '' : 's'}`,
      skipped ? `${skipped} already on the canvas.` : undefined,
    )
  }, [nodes, freeSpot, setNodes, setEdges, toast])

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
      })
      setEdges((es) => [...es, toEdge(res.data)])
    } catch (err) {
      toast.error('Could not create that link', friendlyError(err, 'Please try again.'))
    }
  }, [nodes, setEdges, toast])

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
      await api.delete('/topology/map/nodes')
      setNodes([]); setEdges([]); setSelectedNode(null); setSelectedEdge(null)
      setConfirmClear(false)
    } catch (err) {
      toast.error('Could not clear the canvas', friendlyError(err, 'Please try again.'))
    }
  }, [setNodes, setEdges, toast])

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

  // ── Render ────────────────────────────────────────────────────────────────
  const panelNodes = useMemo(
    () => nodes.map((n) => ({ id: n.data.nodeId, device: n.data.device })),
    [nodes],
  )

  if (loading) {
    return <div className="tmap-loading ui-help">Loading your network map…</div>
  }

  return (
    <>
      <div className="tmap-toolbar">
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
        className="card-glass tmap-flow"
        style={{ flex: 1, minHeight: 0, overflow: 'hidden' }}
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
        ) : nodes.length === 0 ? (
          <EmptyState
            icon={PenLine}
            title="Nothing on the canvas yet"
            description={canEdit
              ? 'Search a device by IP above to place it, then drag between nodes to link them. Add subnet places a whole range at once.'
              : 'Nobody has built this diagram yet. Ask an operator to add devices.'}
          />
        ) : (
          <ReactFlow
            nodes={visibleNodes}
            edges={visibleEdges}
            onNodesChange={onNodesChange}
            onEdgesChange={onEdgesChange}
            onNodeDragStop={onNodeDragStop}
            onConnect={canEdit ? onConnect : undefined}
            isValidConnection={isValidConnection}
            onNodeClick={(_e, n) => { setSelectedNode(n); setSelectedEdge(null) }}
            onEdgeClick={(_e, e) => { setSelectedEdge(e); setSelectedNode(null) }}
            onPaneClick={() => { setSelectedNode(null); setSelectedEdge(null) }}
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
            elementsSelectable
            onlyRenderVisibleElements={visibleNodes.length > 250}
            deleteKeyCode={null}
          >
            <Background
              gap={24}
              size={1}
              color={isDark ? 'rgba(255,255,255,0.04)' : 'rgba(0,0,0,0.06)'}
            />
            <Controls
              position="bottom-right"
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
                style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)', borderRadius: 8 }}
              />
            )}
            {(selectedNode || selectedEdge) && (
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
                />
              </Panel>
            )}
          </ReactFlow>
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

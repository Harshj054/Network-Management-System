/**
 * How much of a graph a topology view shows at once.
 *
 * A canvas that renders every device has to zoom out until each one is a few
 * pixels wide, which is the point at which the silhouettes, the status glow
 * and the addressing all stop being readable. Both views therefore open on a
 * budget of devices and grow it on request, which is what lets `fitView`
 * settle at a zoom where a node is actually legible.
 *
 * The order is a breadth-first walk seeded by the best-connected device, so a
 * page is a cluster with its links intact rather than an arbitrary slice that
 * happens to share no edges. Nodes with no links at all come last: they carry
 * the least structure, so they are the cheapest thing to defer.
 */

import { useMemo } from 'react'

/** Devices on the first page. Deliberately small: the fit zoom is set by the
 *  bounding box of what is on screen, so the device count is the main lever
 *  on how large a device looks. */
export const INITIAL_VISIBLE = 16

/** How many more each "See more" adds. */
export const VISIBLE_STEP = 16

/**
 * Node ids, most structurally significant first.
 *
 * Degree decides the seeds and the order neighbours are taken in; the walk
 * itself is what keeps a page connected.
 */
export function visibilityOrder(nodes, edges) {
  const degree = new Map(nodes.map((n) => [n.id, 0]))
  const adjacent = new Map(nodes.map((n) => [n.id, []]))

  for (const e of edges) {
    // An edge can outlive a node here: the designed canvas drops a node from
    // state before the map refetch replaces the edge list.
    if (!adjacent.has(e.source) || !adjacent.has(e.target)) continue
    degree.set(e.source, degree.get(e.source) + 1)
    degree.set(e.target, degree.get(e.target) + 1)
    adjacent.get(e.source).push(e.target)
    adjacent.get(e.target).push(e.source)
  }

  const seeds = [...nodes].sort((a, b) => (
    (degree.get(b.id) - degree.get(a.id))
    || String(a.id).localeCompare(String(b.id), undefined, { numeric: true })
  ))

  const seen = new Set()
  const order = []

  for (const seed of seeds) {
    if (seen.has(seed.id)) continue
    seen.add(seed.id)
    order.push(seed.id)

    const queue = [seed.id]
    while (queue.length > 0) {
      const current = queue.shift()
      const neighbours = [...adjacent.get(current)]
        .sort((a, b) => degree.get(b) - degree.get(a))
      for (const next of neighbours) {
        if (seen.has(next)) continue
        seen.add(next)
        order.push(next)
        queue.push(next)
      }
    }
  }

  return order
}

const NO_PINS = new Set()

/**
 * The first `limit` nodes of that order, plus every link whose two ends are
 * both on screen.
 *
 * Half-drawn edges are excluded rather than clipped: an arrow into empty space
 * reads as a link to something that is not there, which is a worse lie than
 * showing the device count honestly in the bar underneath.
 *
 * `pinned` ids are shown whatever the budget says. A device the user just
 * placed or searched for has no links yet, so the connectivity order would
 * rank it last and the canvas would appear to swallow it.
 */
export function useProgressiveGraph(nodes, edges, limit, pinned = NO_PINS) {
  const order = useMemo(() => visibilityOrder(nodes, edges), [nodes, edges])

  return useMemo(() => {
    if (limit >= nodes.length) {
      return { order, visibleNodes: nodes, visibleEdges: edges, hiddenCount: 0 }
    }
    const show = new Set(order.slice(0, limit))
    for (const id of pinned) show.add(id)
    const visibleNodes = nodes.filter((n) => show.has(n.id))
    const visibleEdges = edges.filter((e) => show.has(e.source) && show.has(e.target))
    return {
      order,
      visibleNodes,
      visibleEdges,
      hiddenCount: nodes.length - visibleNodes.length,
    }
  }, [nodes, edges, order, limit, pinned])
}

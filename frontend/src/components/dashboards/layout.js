/** Push overlapping widgets down so nothing sits on top of anything else. */
export function compact(items, movedId) {
  const sorted = [...items].sort((a, b) => (a.id === movedId ? -1 : b.id === movedId ? 1 : a.y - b.y || a.x - b.x))
  const placed = []
  for (const it of sorted) {
    const w = { ...it }
    const hit = () => placed.find((p) => w.x < p.x + p.w && p.x < w.x + w.w && w.y < p.y + p.h && p.y < w.y + w.h)
    let h
    while ((h = hit())) w.y = h.y + h.h
    placed.push(w)
  }
  return placed
}

/* Sensible source for each type, so a new widget previews something. */
const DEFAULT_SOURCE = { alarms: 'alarms', kpi: 'kpi', map: 'devices', tile: 'devices', gauge: 'metric' }
export const DEFAULT_SIZE = { tile: [3, 2], gauge: [3, 3], kpi: [4, 3], table: [6, 4], alarms: [6, 4],
  map: [6, 5], line: [6, 4], area: [6, 4], bar: [6, 4], pie: [4, 4], topn: [4, 4] }
export function blankWidget(type = 'tile') {
  const [w, h] = DEFAULT_SIZE[type] || [4, 3]
  return { title: '', type, w, h, config: { source: DEFAULT_SOURCE[type] || 'metric', metric: 'cpu_utilization', aggregation: 'avg', period: '24h' } }
}

import { feature } from 'topojson-client'

/* Offline world basemap for the geo view: Natural Earth country outlines
   (world-atlas, public domain), bundled with the app so the map works with
   no tile server and no internet. The 1:110m set is used when zoomed out and
   the more detailed 1:50m set from zoom 5; each is loaded on first use.

   Paths are projected once into zoom-0 Web Mercator pixels (a 256px world)
   and scaled by the map, so panning and zooming never re-project. */

const TILE = 256
const MAX_LAT = 85.05112878
const cache = {}

function px(lon, lat) {
  const la = Math.max(-MAX_LAT, Math.min(MAX_LAT, lat)) * Math.PI / 180
  return [
    ((lon + 180) / 360) * TILE,
    ((1 - Math.log(Math.tan(la) + 1 / Math.cos(la)) / Math.PI) / 2) * TILE,
  ]
}

function ringPath(ring) {
  // A ring that crosses the antimeridian (Russia, Fiji) is unwrapped so it
  // does not streak across the whole map; world copies cover the far side.
  let prev = null
  let out = ''
  for (let [lon, lat] of ring) {
    if (prev !== null) {
      while (lon - prev > 180) lon -= 360
      while (lon - prev < -180) lon += 360
    }
    prev = lon
    const [x, y] = px(lon, lat)
    out += `${out ? 'L' : 'M'}${x.toFixed(3)} ${y.toFixed(3)}`
  }
  return `${out}Z`
}

function toPaths(topo) {
  const fc = feature(topo, topo.objects.countries)
  const paths = []
  for (const f of fc.features) {
    const g = f.geometry
    if (!g) continue
    const polys = g.type === 'Polygon' ? [g.coordinates] : g.type === 'MultiPolygon' ? g.coordinates : []
    let d = ''
    for (const poly of polys) for (const ring of poly) d += ringPath(ring)
    if (d) paths.push({ key: f.id ?? f.properties?.name, name: f.properties?.name, d })
  }
  return paths
}

export function basemapLevel(z) {
  return z >= 5 ? '50m' : '110m'
}

export function loadBasemap(level) {
  if (!cache[level]) {
    const load = level === '50m'
      ? import('world-atlas/countries-50m.json')
      : import('world-atlas/countries-110m.json')
    cache[level] = load.then((m) => toPaths(m.default || m)).catch((e) => {
      delete cache[level]
      throw e
    })
  }
  return cache[level]
}

export { TILE as BASEMAP_TILE }

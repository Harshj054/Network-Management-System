import { useEffect, useMemo, useState } from 'react'
import api from '../../api'

/* Baseline bands for a device's charts (Task 4.2). One request lists the
   device's baselined series; a band is fetched only for charted series that
   have one, so a device without sigma profiles costs a single call. */

export default function useBaselineBands(deviceId, metrics, hours, enabled = true) {
  const [series, setSeries] = useState([])
  const [bands, setBands] = useState({})
  const wanted = metrics.join(',')

  useEffect(() => {
    if (!enabled || !deviceId) return undefined
    let cancelled = false
    api.get(`/baselines/device/${deviceId}`)
      .then((r) => { if (!cancelled) setSeries(r.data || []) })
      .catch(() => { if (!cancelled) setSeries([]) })
    return () => { cancelled = true }
  }, [deviceId, enabled])

  useEffect(() => {
    const charted = series.filter((s) => (s.label_hash || '') === '' && wanted.split(',').includes(s.metric_name))
    if (!charted.length) return undefined
    let cancelled = false
    const h = Math.min(Math.max(Math.ceil(hours), 1), 744)
    Promise.all(charted.map((s) => api.get('/baselines/band', {
      params: { device_id: deviceId, metric_name: s.metric_name, label_hash: '', hours: h, profile_id: s.profile_id },
    }).then((r) => [s.metric_name, r.data]).catch(() => [s.metric_name, null])))
      .then((pairs) => { if (!cancelled) setBands(Object.fromEntries(pairs.filter(([, b]) => b && b.points?.length))) })
    return () => { cancelled = true }
  }, [series, deviceId, hours, wanted])

  // Bands fetched for series no longer charted (or none at all) are ignored.
  return useMemo(() => {
    const keep = new Set(series.filter((s) => (s.label_hash || '') === '' && wanted.split(',').includes(s.metric_name)).map((s) => s.metric_name))
    return Object.fromEntries(Object.entries(bands).filter(([k]) => keep.has(k)))
  }, [bands, series, wanted])
}

/** Add `<metric>_sigma` [lo, hi], `_mean`, `_rhi`, `_rlo` to chart rows (row.t ISO). */
export function withBands(rows, bands) {
  const keys = Object.keys(bands)
  if (!keys.length || !rows.length) return rows
  const prepared = keys.map((k) => [k, bands[k].points.map((p) => ({ ...p, ms: Date.parse(p.t) }))])
  return rows.map((row) => {
    const t = Date.parse(row.t)
    const out = { ...row }
    for (const [k, pts] of prepared) {
      let pt = null
      for (const p of pts) { if (p.ms <= t) pt = p; else break }
      if (!pt) continue
      out[`${k}_sigma`] = [pt.lower ?? pt.mean, pt.upper ?? pt.mean]
      out[`${k}_mean`] = pt.mean
      out[`${k}_rhi`] = pt.reset_upper
      out[`${k}_rlo`] = pt.reset_lower
    }
    return out
  })
}

export const useMemoBands = (rows, bands) => useMemo(() => withBands(rows, bands), [rows, bands])

import { useEffect, useState } from 'react'
import api from '../../api'
import { severityMeta } from '../ui/severity'

/* Threshold Model v2 (RFP #10, #11): shared vocabulary for the Thresholds
   page, the device tab and the group tab. */

export const OFF_REASON = {
  disabled: "Don't alarm",
  profile_off: 'Profile switched off',
  none: 'No threshold',
}

export const SCOPE_LABEL = {
  global: 'Global default',
  critical: 'Critical devices',
  group: 'Group',
  branch: 'Branch',
  device: 'This device',
}

/** "85 %", "12.5 Mbps", "3" — the unit from the catalog. */
export function fmtValue(v, unit) {
  if (v === null || v === undefined || v === '') return '—'
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v)
  const s = Math.abs(n) >= 100 ? n.toFixed(0) : Math.abs(n) >= 10 ? n.toFixed(1) : n.toFixed(2).replace(/\.?0+$/, '')
  if (!unit) return s
  return unit === '%' ? `${s}%` : `${s} ${unit}`
}

/** "Critical ≥ 95 (clear < 90) · Major ≥ 85 …" */
export function levelSummary(levels, polarity, unit) {
  if (!levels?.length) return '—'
  const op = polarity === 'falling' ? '≤' : '≥'
  return levels.map((l) => `${severityMeta(l.severity).label} ${op} ${fmtValue(l.set_value, unit)}`).join(' · ')
}

/** The threshold catalog, loaded once per component tree. */
let catalogPromise = null
export function loadCatalog() {
  if (!catalogPromise) {
    catalogPromise = api.get('/thresholds/catalog').then((r) => r.data)
      .catch((e) => { catalogPromise = null; throw e })
  }
  return catalogPromise
}

export function useCatalog(enabled = true) {
  const [cat, setCat] = useState(null)
  useEffect(() => {
    if (!enabled) return undefined
    let cancelled = false
    loadCatalog().then((c) => { if (!cancelled) setCat(c) }).catch(() => {})
    return () => { cancelled = true }
  }, [enabled])
  return cat
}

export function metricMeta(catalog, metric) {
  return catalog?.metrics?.find((m) => m.metric === metric) || { metric, label: metric, unit: '' }
}

import { useCallback, useEffect, useMemo, useState } from 'react'
import api from '../../api'

/* Polling schedules (RFP #18, #19). Every time the UI shows is in IST, the
   organisation's timezone, whatever the browser's own zone is. */

export const ORG_TZ = 'Asia/Kolkata'

export const COMPONENTS = [
  { key: 'availability', label: 'Availability (ping)', help: 'Up/down and response time' },
  { key: 'system', label: 'CPU, memory, uptime' },
  { key: 'interfaces', label: 'Interfaces', help: 'Traffic, errors, status' },
  { key: 'storage', label: 'Storage' },
  { key: 'processes', label: 'Processes and software' },
  { key: 'vendor', label: 'Vendor data', help: 'Printer supplies, firewall health' },
  { key: 'inventory', label: 'Inventory', help: 'Name, location, model' },
  { key: 'wan_qos', label: 'WAN QoS probes', help: 'IP SLA, RPM, NQA and NMS ICMP' },
  { key: 'cbqos', label: 'CBQoS', help: 'Cisco class-based QoS policies' },
  { key: 'hardware', label: 'Hardware inventory', help: 'ENTITY-MIB modules and serials' },
]
export const COMPONENT_LABEL = Object.fromEntries(
  [['all', 'All components'], ...COMPONENTS.map((c) => [c.key, c.label])],
)


export function fmtInterval(seconds) {
  if (seconds === null || seconds === undefined) return 'Not polled'
  if (seconds < 60) return `${seconds} s`
  if (seconds < 3600) {
    const m = seconds / 60
    return Number.isInteger(m) ? `${m} min` : `${Math.floor(m)} min ${seconds % 60} s`
  }
  const h = seconds / 3600
  return Number.isInteger(h) ? `${h} h` : `${Math.round(seconds / 60)} min`
}

export function fmtIst(iso, withDate = true) {
  if (!iso) return '—'
  const opts = withDate
    ? { timeZone: ORG_TZ, weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false }
    : { timeZone: ORG_TZ, hour: '2-digit', minute: '2-digit', hour12: false }
  return `${new Date(iso).toLocaleString('en-IN', opts)} IST`
}

/** Component limits and the profile library, loaded once per panel. */
export function usePollingMeta() {
  const [limits, setLimits] = useState({})
  const [profiles, setProfiles] = useState([])
  const reload = useCallback(async () => {
    try {
      const [l, p] = await Promise.all([api.get('/polling/limits'), api.get('/polling/profiles')])
      setLimits(Object.fromEntries(l.data.map((x) => [x.component, x])))
      setProfiles(p.data)
    } catch {
      /* the panel shows its own error for the main request */
    }
  }, [])
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { reload() }, [reload])
  return { limits, profiles, reload }
}

export function boundsFor(limits, component) {
  if (component === 'all') {
    const all = Object.values(limits)
    return {
      minimum: Math.min(...all.map((l) => l.minimum), 10),
      maximum: Math.max(...all.map((l) => l.maximum), 3600),
    }
  }
  return limits[component] || { minimum: 10, maximum: 3600 }
}

/** What a saved policy row means, for the dialog's `current`. */
export function currentFrom(policy, effective) {
  const inherited = effective && !policy
    ? `${fmtInterval(effective.interval)} from ${effective.source?.label}` : null
  if (!policy) return { mode: 'inherit', inherited }
  return {
    mode: !policy.enabled ? 'off' : policy.profile_id ? 'profile' : 'interval',
    interval: policy.interval_seconds,
    profile_id: policy.profile_id,
    policy_id: policy.id,
  }
}

export function useOwnPolicies(scopeType, scopeId) {
  const [policies, setPolicies] = useState([])
  const reload = useCallback(async () => {
    const params = { scope_type: scopeType }
    if (scopeId !== null && scopeId !== undefined) params.scope_id = scopeId
    const r = await api.get('/polling/policies', { params })
    setPolicies(r.data)
  }, [scopeType, scopeId])
  const byKey = useMemo(() => {
    const m = new Map()
    for (const p of policies) m.set(`${p.component}|${p.target || ''}`, p)
    return m
  }, [policies])
  return { policies, byKey, reload }
}

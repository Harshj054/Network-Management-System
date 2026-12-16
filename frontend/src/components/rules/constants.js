import { useEffect, useMemo, useState } from 'react'
import api from '../../api'

/* Constants and helpers shared by the Phase 4 editors (kept apart from the
   components so fast refresh works). */

export const SCOPE_LABEL = {
  all: 'Every device', critical: 'Critical devices', group: 'A group', branch: 'A branch',
  device: 'One device', link_group: 'An aggregation link (link group)',
}
export const SEVERITIES = ['critical', 'major', 'minor', 'warning']
export const IMPACTS = ['high', 'medium', 'low']
export const ALARM_SOURCES = ['threshold', 'availability', 'syslog', 'trap', 'rule', 'engine',
  'baseline', 'event', 'sla', 'link', 'flood']
export const CATEGORIES = ['performance', 'capacity', 'availability', 'security', 'configuration',
  'information', 'other']

export function useScopeOptions(withLinks = false) {
  const [groups, setGroups] = useState([])
  const [devices, setDevices] = useState([])
  const [links, setLinks] = useState([])
  useEffect(() => {
    api.get('/subnet-groups').then((r) => setGroups(r.data || [])).catch(() => {})
    api.get('/devices').then((r) => setDevices(r.data || [])).catch(() => {})
    if (withLinks) api.get('/link-groups').then((r) => setLinks(r.data || [])).catch(() => {})
  }, [withLinks])
  const branches = useMemo(() => groups.flatMap((g) => (g.branches || []).map((b) => ({ ...b, group: g.name }))), [groups])
  return { groups, devices, links, branches }
}

export const scopeIdOut = (type, id) => (['all', 'critical'].includes(type) ? null : (id ? Number(id) : null))
export const toRows = (obj) => Object.entries(obj || {}).map(([k, v]) => ({ k, v: Array.isArray(v) ? v.join(', ') : String(v) }))
export const fromRows = (rows) => Object.fromEntries(rows.filter((r) => r.k.trim()).map((r) => [r.k.trim(), r.v]))

/* Event fields a source mapping may set (Task 4.3). */
export const MAPPING_FIELDS = ['message', 'severity', 'host', 'ip', 'device_id', 'external_id', 'key',
  'status', 'occurred_at', 'category']

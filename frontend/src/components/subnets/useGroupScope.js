import { useCallback, useEffect, useMemo, useState } from 'react'
import api from '../../api'

const NOTHING = new Set()

function remembered(key) {
  try { return localStorage.getItem(key) || '' } catch { return '' }
}

/**
 * The group a page is narrowed to, remembered per page.
 *
 * `value` is '' for everything, 'g:<group>' or 'g:<group>:<branch>'. `scopeIds`
 * is the Set of device ids to show, or null for no filter. While a selection is
 * resolving it is an empty Set, so a page never flashes everything first.
 */
export default function useGroupScope(storageKey, withDeviceIds = true) {
  const [groups, setGroups] = useState([])
  const [value, setValueState] = useState(() => remembered(storageKey))
  const [resolved, setResolved] = useState({ key: '', ids: null })

  const setValue = useCallback((next) => {
    setValueState(next)
    try {
      if (next) localStorage.setItem(storageKey, next)
      else localStorage.removeItem(storageKey)
    } catch { /* the selection still applies for this visit */ }
  }, [storageKey])

  useEffect(() => {
    let cancelled = false
    api.get('/subnet-groups')
      .then((r) => { if (!cancelled) setGroups(r.data) })
      .catch(() => {})
    return () => { cancelled = true }
  }, [])

  useEffect(() => {
    if (!value || !withDeviceIds) return undefined
    let cancelled = false
    const [, groupId, branchId] = value.split(':')
    api.get(`/subnet-groups/${groupId}/device-ids`, { params: branchId ? { branch_id: branchId } : {} })
      .then((r) => { if (!cancelled) setResolved({ key: value, ids: new Set(r.data) }) })
      .catch(() => {
        // Deleted since it was remembered, or access was removed.
        if (!cancelled) setValue('')
      })
    return () => { cancelled = true }
  }, [value, setValue, withDeviceIds])

  const pending = Boolean(value) && resolved.key !== value
  const scopeIds = useMemo(() => {
    if (!value) return null
    return pending ? NOTHING : resolved.ids
  }, [value, pending, resolved])

  return { groups, value, setValue, scopeIds, pending }
}

/** `{ group_id, branch_id }` for a selection, for APIs that filter themselves. */
export function groupParams(value) {
  if (!value) return {}
  const [, groupId, branchId] = value.split(':')
  return { group_id: groupId, ...(branchId ? { branch_id: branchId } : {}) }
}

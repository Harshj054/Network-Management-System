import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react'
import api from '../api'
import { useRealtime } from './RealtimeContext'

/* Which devices are in a maintenance window right now (Task 3.1). One fetch
   for the whole app, refreshed when a window starts, ends or is edited (K4
   `maintenance` event) and every minute as a backstop. */

const MaintenanceContext = createContext({ devices: {}, info: () => null, reload: () => {} })
const REFRESH_MS = 60_000

export function MaintenanceProvider({ children }) {
  const { maintenanceVersion } = useRealtime() || {}
  const [devices, setDevices] = useState({})

  const reload = useCallback(() => {
    api.get('/maintenance/active')
      .then((r) => setDevices(r.data?.devices || {}))
      .catch(() => {})
  }, [])

  useEffect(() => {
    reload()
    const t = setInterval(reload, REFRESH_MS)
    return () => clearInterval(t)
  }, [reload, maintenanceVersion])

  const value = useMemo(() => ({
    devices,
    reload,
    /** The active occurrences covering a device, or null. */
    info: (id) => {
      const list = devices[String(id)]
      return list && list.length ? list : null
    },
  }), [devices, reload])

  return <MaintenanceContext.Provider value={value}>{children}</MaintenanceContext.Provider>
}

// eslint-disable-next-line react-refresh/only-export-components
export function useMaintenance() {
  return useContext(MaintenanceContext)
}

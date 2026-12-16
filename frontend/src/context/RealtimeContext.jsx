import { createContext, useContext, useState, useCallback } from 'react'
import useWebSocket from '../hooks/useWebSocket'

const RealtimeContext = createContext(null)

export function RealtimeProvider({ children }) {
  const [deviceStatuses, setDeviceStatuses] = useState({})
  const [latestMetrics, setLatestMetrics] = useState({})
  const [lastEvent, setLastEvent] = useState(null)
  const [alerts, setAlerts] = useState([])
  const [alertBanner, setAlertBanner] = useState(null)
  // Bumped on every alarm event (new, or an existing one changed), so lists
  // can refresh without each page parsing the feed.
  const [alarmVersion, setAlarmVersion] = useState(0)
  // Maintenance windows started, ended or edited (Task 3.1), and SLA or link
  // standings that changed state (Tasks 3.2, 3.3).
  const [maintenanceVersion, setMaintenanceVersion] = useState(0)
  const [slaVersion, setSlaVersion] = useState(0)
  // Rule engine and sigma profiles firing (4.1, 4.2), third-party events
  // stored (4.3) and alarm workflow changes (4.4). No toasts for these.
  const [ruleVersion, setRuleVersion] = useState(0)
  const [eventVersion, setEventVersion] = useState(0)
  const [workflowVersion, setWorkflowVersion] = useState(0)
  // Pop-up or audio notices for this user landed in their inbox (Task 5.1).
  // The server sends these only to the people they name.
  const [notificationVersion, setNotificationVersion] = useState(0)

  const handleMessage = useCallback((data) => {
    if (data.type === 'poll_result') {
      setDeviceStatuses((prev) => ({ ...prev, [data.device_id]: data.status }))
      if (data.metrics && Object.keys(data.metrics).length > 0) {
        setLatestMetrics((prev) => ({
          ...prev,
          [data.device_id]: { ...prev[data.device_id], ...data.metrics, _timestamp: data.timestamp },
        }))
      }
      setLastEvent(data)
    }
    if (data.type === 'alert' || data.type === 'alarm_update') {
      setAlarmVersion((v) => v + 1)
    }
    if (data.type === 'maintenance') {
      setMaintenanceVersion((v) => v + 1)
    }
    if (data.type === 'sla') {
      setSlaVersion((v) => v + 1)
    }
    if (data.type === 'rule') setRuleVersion((v) => v + 1)
    if (data.type === 'event') setEventVersion((v) => v + 1)
    if (data.type === 'workflow') setWorkflowVersion((v) => v + 1)
    if (data.type === 'notification') setNotificationVersion((v) => v + 1)
    if (data.type === 'alert') {
      setAlerts((prev) => [data, ...prev].slice(0, 50))
      setAlertBanner(data)
      setTimeout(() => setAlertBanner(null), 8000)
    }
  }, [])

  useWebSocket(handleMessage)

  const dismissBanner = useCallback(() => setAlertBanner(null), [])

  return (
    <RealtimeContext.Provider value={{
      deviceStatuses, latestMetrics, lastEvent,
      alerts, alertBanner, dismissBanner, alarmVersion, maintenanceVersion, slaVersion,
      ruleVersion, eventVersion, workflowVersion, notificationVersion,
    }}>
      {children}
    </RealtimeContext.Provider>
  )
}

export function useRealtime() {
  return useContext(RealtimeContext)
}

import { lazy, Suspense } from 'react'
import { BrowserRouter, Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { ThemeProvider } from './context/ThemeContext'
import { AuthProvider, useAuth } from './context/AuthContext'
import { RealtimeProvider } from './context/RealtimeContext'
import { MaintenanceProvider } from './context/MaintenanceContext'
import { ToastProvider } from './components/ui'
import ProtectedRoute from './components/ProtectedRoute'
import MainLayout from './components/Layout/MainLayout'
import PageLoader from './components/PageLoader'
import Login from './pages/Login'

/**
 * Routes are split so the first paint does not carry every page's dependencies.
 * The heavy ones are the reason: DeviceDetail pulls recharts + the diff viewer +
 * xterm, and Topology pulls the whole ReactFlow canvas. Bundled eagerly they put
 * ~1.4 MB in front of the login screen, which nobody has navigated to yet.
 *
 * Login stays eager — it is the first thing an unauthenticated user sees, and
 * lazy-loading it would only add a spinner before the spinner.
 */
const Dashboard = lazy(() => import('./pages/Dashboard'))
const Inventory = lazy(() => import('./pages/Inventory'))
const DeviceDetail = lazy(() => import('./pages/DeviceDetail'))
const Credentials = lazy(() => import('./pages/Credentials'))
const Discovery = lazy(() => import('./pages/Discovery'))
const Topology = lazy(() => import('./pages/Topology'))
const Alerts = lazy(() => import('./pages/Alerts'))
const Logs = lazy(() => import('./pages/Logs'))
const Audit = lazy(() => import('./pages/Audit'))
const SubnetGroups = lazy(() => import('./pages/SubnetGroups'))
const Accounts = lazy(() => import('./pages/Accounts'))
const Polling = lazy(() => import('./pages/Polling'))
const Traffic = lazy(() => import('./pages/Traffic'))
const Thresholds = lazy(() => import('./pages/Thresholds'))
const Maintenance = lazy(() => import('./pages/Maintenance'))
const Sla = lazy(() => import('./pages/Sla'))
const EventSources = lazy(() => import('./pages/EventSources'))
const WorkflowSettings = lazy(() => import('./pages/WorkflowSettings'))
const Notifications = lazy(() => import('./pages/Notifications'))
const ChangePassword = lazy(() => import('./pages/ChangePassword'))
const MibBrowserContainer = lazy(() => import('./components/mib/MibBrowserContainer'))
// Phase 8: WAN QoS, virtualization, hardware lifecycle.
const WanQos = lazy(() => import('./pages/WanQos'))
const Lifecycle = lazy(() => import('./pages/Lifecycle'))
// Phase 9: custom dashboards, KPIs, scheduled reports.
const Dashboards = lazy(() => import('./pages/Dashboards'))
const Kpis = lazy(() => import('./pages/Kpis'))
const Reports = lazy(() => import('./pages/Reports'))
// Phase 10: remote/regional pollers and OT edges.

/**
 * A route that moved. Keeps the query string (and hash) so bookmarks and links
 * still land on the same view: `params` adds or overrides query values, and
 * `tabMap` renames an old ?tab= key to the new one.
 */
function Moved({ to, params = {}, tabMap = {} }) {
  const { search, hash } = useLocation()
  const [path, fixed = ''] = to.split('?')
  const q = new URLSearchParams(search)
  new URLSearchParams(fixed).forEach((v, k) => { if (!q.has(k)) q.set(k, v) })
  Object.entries(params).forEach(([k, v]) => q.set(k, v))
  const tab = q.get('tab')
  if (tab && tabMap[tab]) q.set('tab', tabMap[tab])
  const qs = q.toString()
  return <Navigate to={`${path}${qs ? `?${qs}` : ''}${hash}`} replace />
}

/** A page for a few roles only; everyone else goes home. Sits inside ProtectedRoute. */
function RolesOnly({ roles, children }) {
  const { user } = useAuth()
  return roles.includes(user?.role) ? children : <Navigate to="/" replace />
}

function App() {
  return (
    <ThemeProvider>
      <BrowserRouter>
        <AuthProvider>
        <ToastProvider>
          <Routes>
            <Route path="/login" element={<Login />} />
            <Route
              path="/change-password"
              element={
                <ProtectedRoute>
                  <Suspense fallback={<PageLoader />}>
                    <ChangePassword />
                  </Suspense>
                </ProtectedRoute>
              }
            />
            <Route
              path="/*"
              element={
                <ProtectedRoute>
                  <RealtimeProvider>
                    <MaintenanceProvider>
                    <MainLayout>
                      {/* One boundary for the whole routed area: the chunk for
                          the next page loads while this stays on screen. */}
                      <Suspense fallback={<PageLoader />}>
                        <Routes>
                          <Route path="/" element={<Dashboard />} />
                          <Route path="/inventory" element={<Inventory />} />
                          <Route path="/inventory/:id" element={<DeviceDetail />} />
                          <Route path="/credentials" element={<Credentials />} />
                          <Route path="/discovery" element={<Discovery />} />
                          <Route path="/topology" element={<Topology />} />
                          <Route path="/traffic" element={<Traffic />} />
                          <Route path="/alerts" element={<Alerts />} />
                          <Route path="/logs" element={<Logs />} />
                          <Route path="/maintenance" element={<Maintenance />} />
                          <Route path="/sla" element={<Sla />} />
                          {/* Merged into Thresholds & rules. */}
                          <Route path="/rules" element={<Moved to="/thresholds" params={{ tab: 'rules' }} />} />
                          <Route path="/baselines" element={<Moved to="/thresholds" params={{ tab: 'dynamic' }} />} />
                          <Route
                            path="/event-sources"
                            element={<ProtectedRoute adminOnly><EventSources /></ProtectedRoute>}
                          />
                          <Route
                            path="/workflow"
                            element={<ProtectedRoute adminOnly><WorkflowSettings /></ProtectedRoute>}
                          />
                          <Route path="/notifications" element={<Notifications />} />
                          <Route path="/audit" element={<Audit />} />
                          <Route path="/subnets" element={<Navigate to="/groups" replace />} />
                          <Route
                            path="/groups"
                            element={<ProtectedRoute adminOnly><SubnetGroups /></ProtectedRoute>}
                          />
                          <Route
                            path="/groups/:groupId"
                            element={<ProtectedRoute adminOnly><SubnetGroups /></ProtectedRoute>}
                          />
                          <Route
                            path="/accounts"
                            element={<ProtectedRoute adminOnly><Accounts /></ProtectedRoute>}
                          />
                          {/* Polling settings + pollers; each tab checks the role itself. */}
                          <Route
                            path="/polling"
                            element={<RolesOnly roles={['admin', 'operator', 'auditor']}><Polling /></RolesOnly>}
                          />
                          {/* Thresholds & rules: admins get every tab, others Dynamic and Rules. */}
                          <Route path="/thresholds" element={<Thresholds />} />
                          <Route path="/mib" element={<MibBrowserContainer />} />
                          <Route path="/wan-qos" element={<WanQos />} />
                          {/* Merged into Inventory's Virtualization view. */}
                          <Route path="/virtualization" element={<Moved to="/inventory" params={{ view: 'virt' }} />} />
                          {/* Merged into Polling (Remote pollers and Device placement tabs). */}
                          <Route
                            path="/pollers"
                            element={<Moved to="/polling?tab=remote" tabMap={{ nodes: 'remote', placement: 'placement', assignments: 'assignments' }} />}
                          />
                          <Route path="/lifecycle" element={<Lifecycle />} />
                          <Route path="/dashboards" element={<Dashboards />} />
                          <Route path="/dashboards/:id" element={<Dashboards />} />
                          <Route path="/kpis" element={<Kpis />} />
                          <Route path="/reports" element={<Reports />} />
                          {/* Merged into Reports (Schedules tab; delivery targets are a section of it). */}
                          <Route
                            path="/report-schedules"
                            element={<Moved to="/reports?tab=schedules" tabMap={{ schedules: 'schedules', targets: 'targets' }} />}
                          />
                        </Routes>
                      </Suspense>
                    </MainLayout>
                    </MaintenanceProvider>
                  </RealtimeProvider>
                </ProtectedRoute>
              }
            />
          </Routes>
        </ToastProvider>
        </AuthProvider>
      </BrowserRouter>
    </ThemeProvider>
  )
}

export default App

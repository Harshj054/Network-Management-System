import { lazy, Suspense } from 'react'
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'
import { ThemeProvider } from './context/ThemeContext'
import { AuthProvider } from './context/AuthContext'
import { RealtimeProvider } from './context/RealtimeContext'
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
const ChangePassword = lazy(() => import('./pages/ChangePassword'))
const MibBrowserContainer = lazy(() => import('./components/mib/MibBrowserContainer'))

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
                          <Route path="/alerts" element={<Alerts />} />
                          <Route path="/logs" element={<Logs />} />
                          <Route path="/audit" element={<Audit />} />
                          <Route path="/subnets" element={<Navigate to="/groups" replace />} />
                          <Route
                            path="/groups"
                            element={<ProtectedRoute adminOnly><SubnetGroups /></ProtectedRoute>}
                          />
                          <Route path="/mib" element={<MibBrowserContainer />} />
                        </Routes>
                      </Suspense>
                    </MainLayout>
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

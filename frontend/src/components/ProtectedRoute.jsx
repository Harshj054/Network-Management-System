import { Navigate, useLocation } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import PageLoader from './PageLoader'
import { hiddenFromUser, homePath } from '../utils/access'

export const CHANGE_PASSWORD_PATH = '/change-password'

export default function ProtectedRoute({ children, adminOnly = false }) {
  const { user, loading } = useAuth()
  const { pathname } = useLocation()

  if (loading) {
    return (
      <div
        className="flex items-center justify-center min-h-screen"
        style={{ background: 'var(--gradient-bg)' }}
        role="status"
        aria-label="Verifying session"
      >
        <PageLoader variant="default" label="Verifying session" />
      </div>
    )
  }

  if (!user) return <Navigate to="/login" replace />
  // The API refuses this account everything else until it has a new password.
  if (user.must_change_password && pathname !== CHANGE_PASSWORD_PATH) {
    return <Navigate to={CHANGE_PASSWORD_PATH} replace />
  }
  if (hiddenFromUser(user, pathname.replace(/(.)\/+$/, '$1'))) {
    return <Navigate to={homePath(user)} replace />
  }
  if (adminOnly && user.role !== 'admin') return <Navigate to="/" replace />
  return children
}

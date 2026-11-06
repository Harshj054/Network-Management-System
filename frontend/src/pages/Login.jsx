import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import { ShieldCheck } from 'lucide-react'
import { Button, TextField, PasswordField, Callout, friendlyError } from '../components/ui'
import {
  BrandLogo, COMPANY_NAME, ProductMark, ProductWordmark,
} from '../components/Layout/BrandFooter'
import OrbitScene from '../components/login/OrbitScene'
import './login.css'

export default function Login() {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const { login } = useAuth()
  const navigate = useNavigate()

  const handleSubmit = async (e) => {
    e.preventDefault()
    setError('')
    setSubmitting(true)
    try {
      await login(username, password)
      navigate('/', { replace: true })
    } catch (err) {
      setError(friendlyError(err, 'Sign in failed. Check your username and password.'))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    // data-theme keeps the form's colours dark while the app is in light theme.
    <div className="login" data-theme="dark">
      <OrbitScene busy={submitting} />

      <div className="login-intro">
        <p className="login-headline">Every device on your network, in one orbit.</p>
        <p className="login-summary">
          Monitor, map and manage your network from a single console.
        </p>
      </div>

      <main className="login-panel">
        <div className="login-brand">
          <ProductMark height={44} />
          <ProductWordmark height={23} forceTheme="dark" />
        </div>

        <h1 className="login-title">Sign in</h1>

        <form onSubmit={handleSubmit} className="login-form">
          {error && <Callout tone="danger" icon={ShieldCheck}>{error}</Callout>}

          <TextField
            label="Username"
            required
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
            autoFocus
          />

          <PasswordField
            label="Password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
          />

          <Button
            type="submit"
            variant="primary"
            size="lg"
            block
            loading={submitting}
            className="login-submit"
          >
            {submitting ? 'Signing in…' : 'Sign in'}
          </Button>
        </form>

        <p className="login-notice">Authorised access only. All sessions are logged.</p>

        <div className="login-maker">
          <BrandLogo height={26} alt="Virtual Galaxy" forceTheme="dark" />
          <span>{COMPANY_NAME}</span>
        </div>
      </main>
    </div>
  )
}

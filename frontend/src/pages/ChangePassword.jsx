import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowLeft, Check, KeyRound, ShieldCheck } from 'lucide-react'
import { useAuth } from '../context/AuthContext'
import api from '../api'
import { Button, Callout, PasswordField, friendlyError, useToast } from '../components/ui'
import BrandFooter, { ProductMark, ProductWordmark } from '../components/Layout/BrandFooter'

/* Mirrors password_problem() in backend/app/core/security.py, which is what
   actually decides. This only shows progress while typing. */
function passwordChecks(password, username, current) {
  const kinds = [/[a-z]/, /[A-Z]/, /\d/, /[^a-zA-Z0-9]/]
    .filter((re) => re.test(password)).length
  return [
    { label: 'At least 10 characters', met: password.length >= 10 },
    { label: 'Three of: lowercase, uppercase, numbers, symbols', met: kinds >= 3 },
    {
      label: 'Does not include your username',
      met: password.length > 0 && !password.toLowerCase().includes((username || '').toLowerCase()),
    },
    { label: 'Different from your current password', met: password.length > 0 && password !== current },
  ]
}

export default function ChangePassword() {
  const { user, logout, refreshUser } = useAuth()
  const navigate = useNavigate()
  const toast = useToast()
  const forced = Boolean(user?.must_change_password)

  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  const checks = useMemo(
    () => passwordChecks(next, user?.username, current),
    [next, user?.username, current],
  )
  const mismatch = confirm.length > 0 && next !== confirm
  const ready = current && checks.every((c) => c.met) && next === confirm

  const submit = async (e) => {
    e.preventDefault()
    if (!ready) return
    setError('')
    setSaving(true)
    try {
      await api.post('/auth/change-password', { current_password: current, new_password: next })
      await refreshUser()
      toast.success('Password changed')
      navigate('/', { replace: true })
    } catch (err) {
      setError(friendlyError(err, 'Your password could not be changed. Please try again.'))
      setSaving(false)
    }
  }

  return (
    <div className="min-h-screen flex flex-col" style={{ background: 'var(--gradient-bg)' }}>
      <main className="flex-1 flex items-center justify-center px-4 py-10">
        <div className="w-full max-w-[400px] anim-fade-up">
          <div className="flex items-center justify-center gap-3 mb-6">
            <ProductMark height={40} />
            <ProductWordmark height={24} />
          </div>

          <form onSubmit={submit} className="card-glass p-6 space-y-4">
            <div>
              <h1 className="ui-section-title" style={{ fontSize: 15 }}>
                {forced ? 'Create your password' : 'Change your password'}
              </h1>
              <p className="ui-help mt-1">
                {forced
                  ? `Signed in as ${user?.username}. Replace the password your administrator gave you to continue.`
                  : `Signed in as ${user?.username}.`}
              </p>
            </div>

            {error && <Callout tone="danger" icon={ShieldCheck}>{error}</Callout>}

            <PasswordField
              label={forced ? 'Password from your administrator' : 'Current password'}
              required
              value={current}
              onChange={(e) => setCurrent(e.target.value)}
              autoComplete="current-password"
              autoFocus
            />
            <PasswordField
              label="New password"
              required
              value={next}
              onChange={(e) => setNext(e.target.value)}
              autoComplete="new-password"
            />
            <ul className="space-y-1 p-0" style={{ listStyle: 'none' }} aria-label="Password requirements">
              {checks.map((c) => (
                <li
                  key={c.label}
                  className="flex items-center gap-1.5 text-[11.5px]"
                  style={{ color: c.met ? 'var(--success)' : 'var(--text-muted)' }}
                >
                  <Check size={12} aria-hidden="true" style={{ opacity: c.met ? 1 : 0.3 }} />
                  {c.label}
                  <span className="sr-only">{c.met ? ' (met)' : ' (not met)'}</span>
                </li>
              ))}
            </ul>
            <PasswordField
              label="Confirm new password"
              required
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              autoComplete="new-password"
              error={mismatch ? 'These passwords do not match' : undefined}
            />

            <Button
              type="submit"
              variant="primary"
              size="lg"
              block
              icon={KeyRound}
              loading={saving}
              disabled={!ready}
            >
              {saving ? 'Changing password…' : 'Change password'}
            </Button>
          </form>

          <div className="text-center mt-4">
            {forced ? (
              <Button variant="ghost" size="sm" onClick={logout}>Sign out</Button>
            ) : (
              <Button variant="ghost" size="sm" icon={ArrowLeft} onClick={() => navigate(-1)}>Back</Button>
            )}
          </div>
        </div>
      </main>
      <BrandFooter />
    </div>
  )
}

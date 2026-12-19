import React, { useLayoutEffect, useRef, useState } from 'react'
import { Eye, EyeOff, ArrowRight, AlertCircle } from 'lucide-react'
import {
  resolveTabAuthSession,
  setAuthSession,
  type AuthSession,
  type AuthUser,
} from '@/utils/authStorage'

interface AuthPanelProps {
  onAuthenticated: (session: AuthSession) => void
  routeMode?: 'login' | 'register'
  changeRoute?: (mode: 'login' | 'register') => void
  sessionNotice?: string | null
}

interface TokenApiResponse {
  access_token: string
  refresh_token: string
  expires_in: number
  user: AuthUser
}

export default function AuthPanel({
  onAuthenticated,
  sessionNotice,
  routeMode,
  changeRoute,
}: AuthPanelProps) {
  const [localMode, setMode] = useState<'login' | 'register'>('login')
  const mode = routeMode ?? localMode
  const [visible, reveal] = useState(false)
  const pending = useRef<AbortController | null>(null)
  useLayoutEffect(() => () => pending.current?.abort(), [])
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [fullName, setFullName] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!email.trim() || !password || pending.current) return
    if (
      mode === 'register' &&
      (Array.from(password).length < 8 ||
        !password.trim() ||
        new TextEncoder().encode(password).length > 72)
    ) {
      setError('Use at least 8 characters and at most 72 UTF-8 bytes for your password.')
      return
    }
    const request = new AbortController()
    pending.current = request

    setSubmitting(true)
    setError(null)
    try {
      const endpoint = mode === 'login' ? '/api/v1/auth/login' : '/api/v1/auth/register'
      const body =
        mode === 'login'
          ? { email: email.trim(), password }
          : {
              email: email.trim(),
              password,
              full_name: fullName.trim() ? fullName.trim() : null,
            }

      const resp = await fetch(endpoint, {
        method: 'POST',
        signal: request.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })

      const data = await resp.json().catch(() => ({}))
      if (!resp.ok) {
        const detail =
          typeof data.detail === 'string'
            ? data.detail
            : Array.isArray(data.detail) && data.detail[0]?.msg
              ? String(data.detail[0].msg)
              : 'Authentication failed.'
        throw new Error(detail)
      }

      if (request.signal.aborted || resolveTabAuthSession().status !== 'anon') return
      if (
        !data.user?.id ||
        !data.user.email ||
        data.user.is_active !== true ||
        typeof data.access_token !== 'string' ||
        !data.access_token ||
        typeof data.refresh_token !== 'string' ||
        !data.refresh_token
      )
        throw new Error('Invalid authentication response.')
      const tokenPayload = data as TokenApiResponse
      const savedSession = setAuthSession({
        accessToken: tokenPayload.access_token,
        refreshToken: tokenPayload.refresh_token,
        expiresIn: tokenPayload.expires_in,
        user: tokenPayload.user,
      })
      setPassword('')
      onAuthenticated(savedSession)
    } catch (err: unknown) {
      if (!request.signal.aborted)
        setError(err instanceof Error ? err.message : 'Authentication failed.')
    } finally {
      if (pending.current === request) {
        pending.current = null
        if (!request.signal.aborted) setSubmitting(false)
      }
    }
  }

  const register = mode === 'register'
  const other = register ? 'login' : 'register'
  return (
    <section className="access" aria-label="Account Authentication">
      <div className="eyebrow">{register ? 'New account' : 'Workspace access'}</div>
      <h1>{register ? 'Create your RepoMind account' : 'Sign in to RepoMind'}</h1>
      {sessionNotice && <p role="status">{sessionNotice}</p>}
      {error && (
        <p role="alert">
          <AlertCircle size={18} />
          {error}
        </p>
      )}
      <form onSubmit={handleSubmit}>
        {register && (
          <>
            <label htmlFor="auth-full-name">Full Name (optional)</label>
            <input
              id="auth-full-name"
              autoComplete="name"
              maxLength={120}
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              placeholder="Your name"
            />
          </>
        )}
        <label htmlFor="auth-email">Email Address</label>
        <input
          id="auth-email"
          required
          type="email"
          autoComplete="email"
          maxLength={320}
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="you@example.com"
        />
        <label htmlFor="auth-password">Password</label>
        <div className="secret">
          <input
            id="auth-password"
            required
            type={visible ? 'text' : 'password'}
            autoComplete={register ? 'new-password' : 'current-password'}
            aria-describedby={register ? 'limits' : undefined}
            maxLength={register ? 128 : 256}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="Enter password"
          />
          <button
            type="button"
            aria-label={visible ? 'Hide password' : 'Show password'}
            onClick={() => reveal(!visible)}
          >
            {visible ? <EyeOff /> : <Eye />}
          </button>
        </div>
        {register && <small id="limits">At least 8 characters, up to 72 UTF-8 bytes.</small>}
        <button className="action" type="submit" disabled={submitting}>
          {register
            ? submitting
              ? 'Creating Account…'
              : 'Create Account'
            : submitting
              ? 'Signing In…'
              : 'Sign In'}
          <ArrowRight />
        </button>
      </form>
      <p>
        {register ? 'Already registered?' : 'New to RepoMind?'}{' '}
        <button
          type="button"
          disabled={submitting}
          onClick={() => {
            setError(null)
            setPassword('')
            if (changeRoute) changeRoute(other)
            else setMode(other)
          }}
        >
          {register ? 'Sign In' : 'Register'}
        </button>
      </p>
    </section>
  )
}

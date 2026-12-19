import { afterEach, it, expect, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from './App'
import RepositoryManager from './components/RepositoryManager'
import {
  AUTH_STORAGE_KEY,
  clearAuthSession,
  getAuthSession,
  setAuthSession,
} from './utils/authStorage'
import { sessionRead } from './utils/useSession'

function account(id: string) {
  return {
    accessToken: 'test-' + id,
    refreshToken: 'refresh-' + id,
    expiresIn: 1800,
    user: {
      id,
      email: id + '@example.com',
      full_name: 'Profile ' + id,
      is_active: true,
      created_at: '2026-01-01',
    },
  }
}
const response = (data: unknown) => new Response(JSON.stringify(data))
function pending() {
  let finish!: (response: Response) => void
  const promise = new Promise<Response>((resolve) => {
    finish = resolve
  })
  return { promise, finish }
}
afterEach(() => {
  cleanup()
  clearAuthSession()
  vi.unstubAllGlobals()
  history.replaceState(null, '', '/')
})

it('redirects a signed-out settings deep link before any private read', async () => {
  history.replaceState(null, '', '/settings')
  const fetcher = vi.fn(async () => response(account('b')))
  vi.stubGlobal('fetch', fetcher)
  render(<App />)
  await screen.findByLabelText('Email Address')
  expect(location.pathname).toBe('/login')
  expect(screen.queryByLabelText('Theme')).toBeNull()
  expect(fetcher).not.toHaveBeenCalled()
})

it('aborts startup verification and ignores a late successful /auth/me across a session switch', async () => {
  history.replaceState(null, '', '/settings')
  setAuthSession(account('a'))
  const first = pending()
  let signal: AbortSignal | null | undefined
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init: RequestInit) => {
      if (url === '/api/v1/health')
        return response({
          status: 'ok',
          database: { status: 'connected' },
          ollama: { status: 'connected' },
        })
      if (new Headers(init.headers).get('authorization') === 'Bearer test-a') {
        signal = init.signal
        return first.promise
      }
      return response({ ...account('b').user, full_name: 'Verified B' })
    }),
  )
  render(<App />)
  await waitFor(() => expect(signal).toBeTruthy())
  expect(screen.queryByText('Profile a')).toBeNull()
  expect(screen.queryByLabelText('Theme')).toBeNull()
  act(() => {
    setAuthSession(account('b'))
    window.dispatchEvent(new StorageEvent('storage', { key: AUTH_STORAGE_KEY }))
  })
  await screen.findByText('Verified B')
  expect(signal?.aborted).toBe(true)
  await act(async () => {
    first.finish(response(account('a').user))
    await first.promise
  })
  expect(screen.queryByText('Profile a')).toBeNull()
  expect(screen.getByText('Verified B')).toBeTruthy()
  expect(getAuthSession()?.user.id).toBe('b')
})

it('does not dispatch a query from an older session even for the same account', async () => {
  const old = setAuthSession(account('a'))
  setAuthSession(account('a'))
  const fetcher = vi.fn()
  vi.stubGlobal('fetch', fetcher)
  await expect(
    sessionRead(old, '/api/v1/auth/me', new AbortController().signal),
  ).rejects.toMatchObject({ name: 'AbortError' })
  expect(fetcher).not.toHaveBeenCalled()
})

it('does not refetch repositories as another user after a late connection succeeds', async () => {
  const session = setAuthSession(account('a'))
  const connect = pending()
  const fetcher = vi.fn(async (url: string) =>
    url.endsWith('/connect') ? connect.promise : response([]),
  )
  vi.stubGlobal('fetch', fetcher)
  const view = render(<RepositoryManager session={session} />)
  fireEvent.change(screen.getByLabelText('Repository URL (HTTPS)'), {
    target: { value: 'https://github.com/demo/sample' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Connect' }))
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))
  view.unmount()
  setAuthSession(account('b'))
  await act(async () => {
    connect.finish(response({ full_name: 'demo/sample' }))
    await connect.promise
  })
  expect(fetcher).toHaveBeenCalledTimes(2)
})

it('rejects multibyte registration passwords exceeding the API byte limit', async () => {
  history.replaceState(null, '', '/register')
  const fetcher = vi.fn()
  vi.stubGlobal('fetch', fetcher)
  render(<App />)
  fireEvent.change(screen.getByLabelText('Email Address'), { target: { value: 'a@example.com' } })
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: '界'.repeat(25) } })
  fireEvent.click(screen.getByRole('button', { name: 'Create Account' }))
  expect((await screen.findByRole('alert')).textContent).toContain('72 UTF-8 bytes')
  expect(fetcher).not.toHaveBeenCalled()
})

it('rejects a profile belonging to another user before any workspace request', async () => {
  history.replaceState(null, '', '/dashboard')
  setAuthSession(account('a'))
  const fetcher = vi.fn(async () => response(account('b').user))
  vi.stubGlobal('fetch', fetcher)
  render(<App />)
  await screen.findByLabelText('Email Address')
  expect(location.pathname).toBe('/login')
  expect(screen.queryByText('Workspace')).toBeNull()
  expect(getAuthSession()).toBeNull()
  expect(fetcher).toHaveBeenCalledTimes(1)
  expect(fetcher).toHaveBeenCalledWith('/api/v1/auth/me', expect.anything())
})

it('discards an obsolete login response when another tab signs in', async () => {
  history.replaceState(null, '', '/login')
  const login = pending()
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      if (url === '/api/v1/auth/login') return login.promise
      return response([])
    }),
  )
  render(<App />)
  fireEvent.change(screen.getByLabelText('Email Address'), { target: { value: 'a@example.com' } })
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'example-password' } })
  fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))
  await screen.findByText('Signing In…')
  act(() => {
    setAuthSession(account('b'))
    window.dispatchEvent(new StorageEvent('storage', { key: AUTH_STORAGE_KEY }))
  })
  await screen.findByText('b@example.com')
  await act(async () => {
    login.finish(
      response({
        user: account('a').user,
        access_token: 'test-a',
        refresh_token: 'test-only',
        expires_in: 1800,
      }),
    )
    await login.promise
  })
  expect(getAuthSession()?.user.id).toBe('b')
  expect(screen.queryByText('a@example.com')).toBeNull()
})

it('keeps an inactive login response outside the protected workspace', async () => {
  history.replaceState(null, '', '/login')
  const fetcher = vi.fn(async () =>
    response({
      user: { ...account('a').user, is_active: false },
      access_token: 'test-a',
      refresh_token: 'test-only',
      expires_in: 1800,
    }),
  )
  vi.stubGlobal('fetch', fetcher)
  render(<App />)
  fireEvent.change(screen.getByLabelText('Email Address'), { target: { value: 'a@example.com' } })
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'example-password' } })
  fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))
  expect((await screen.findByRole('alert')).textContent).toContain(
    'Invalid authentication response',
  )
  expect(getAuthSession()).toBeNull()
  expect(location.pathname).toBe('/login')
  expect(fetcher).toHaveBeenCalledTimes(1)
})

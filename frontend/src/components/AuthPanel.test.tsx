import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import App from '@/App'
import AuthPanel from './AuthPanel'
import { authFetch } from '@/utils/authFetch'
import {
  AUTH_EXPIRED_EVENT,
  AUTH_STORAGE_KEY,
  clearAuthSession,
  getAuthSession,
  setAuthSession,
} from '@/utils/authStorage'

interface Deferred<T> {
  promise: Promise<T>
  resolve: (value: T) => void
  reject: (reason?: unknown) => void
}

function createDeferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })

const makeUser = (id: string, email: string) => ({
  id,
  email,
  full_name: id,
  is_active: true,
  created_at: '2026-12-15T00:00:00Z',
})

describe('Phase 9 AuthPanel and authFetch behavior', () => {
  afterEach(() => {
    clearAuthSession()
    cleanup()
    vi.restoreAllMocks()
  })

  it('registers a user, persists JWT session, and notifies App callback', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse(
        {
          access_token: 'acc-123',
          refresh_token: 'ref-456',
          token_type: 'bearer',
          expires_in: 1800,
          user: {
            id: 'user-1',
            email: 'alice@example.com',
            full_name: 'Alice Dev',
            is_active: true,
            created_at: '2026-12-15T00:00:00Z',
          },
        },
        201
      )
    )
    vi.stubGlobal('fetch', fetchMock)
    const onAuthenticated = vi.fn()

    render(<AuthPanel onAuthenticated={onAuthenticated} />)

    fireEvent.click(screen.getByRole('button', { name: 'Register' }))
    fireEvent.change(screen.getByLabelText('Full Name (optional)'), {
      target: { value: 'Alice Dev' },
    })
    fireEvent.change(screen.getByLabelText('Email Address'), {
      target: { value: 'alice@example.com' },
    })
    fireEvent.change(screen.getByLabelText(/Password/), {
      target: { value: 'StrongPassword123!' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Create Account/i }))

    await waitFor(() => expect(onAuthenticated).toHaveBeenCalledTimes(1))
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/auth/register',
      expect.objectContaining({ method: 'POST' })
    )
    const stored = getAuthSession()
    expect(stored?.accessToken).toBe('acc-123')
    expect(stored?.refreshToken).toBe('ref-456')
    expect(stored?.user.email).toBe('alice@example.com')
    expect(stored?.sessionId).toBeTruthy()
    expect(stored?.generation).toBeGreaterThan(0)
  })

  it('shows server error alert on invalid login credentials', async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(
      jsonResponse({ detail: 'Invalid email or password.' }, 401)
    )
    vi.stubGlobal('fetch', fetchMock)

    render(<AuthPanel onAuthenticated={vi.fn()} />)

    fireEvent.change(screen.getByLabelText('Email Address'), {
      target: { value: 'alice@example.com' },
    })
    fireEvent.change(screen.getByLabelText(/Password/), {
      target: { value: 'WrongPassword1!' },
    })
    const signInButtons = screen.getAllByRole('button', { name: /Sign In/i })
    fireEvent.click(signInButtons[signInButtons.length - 1])

    const alert = await screen.findByRole('alert')
    expect(alert.textContent).toContain('Invalid email or password.')
    expect(getAuthSession()).toBeNull()
  })

  it('refreshes expired access token single-flight for concurrent 401s of the same session', async () => {
    const alice = makeUser('user-a', 'alice@example.com')
    const initial = setAuthSession({
      accessToken: 'a-expired',
      refreshToken: 'a-ref-1',
      expiresIn: 1800,
      user: alice,
    })

    const refreshDeferred = createDeferred<Response>()
    const authHeadersSeen: string[] = []
    let refreshCalls = 0

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/auth/refresh') {
        refreshCalls += 1
        return refreshDeferred.promise
      }
      const auth = new Headers(init?.headers).get('Authorization') ?? ''
      authHeadersSeen.push(auth)
      if (auth === 'Bearer a-expired') {
        return jsonResponse({ detail: 'Expired token' }, 401)
      }
      return jsonResponse({ ok: true, url }, 200)
    })
    vi.stubGlobal('fetch', fetchMock)

    const p1 = authFetch('/api/v1/repositories')
    const p2 = authFetch('/api/v1/comparisons')

    await waitFor(() => expect(refreshCalls).toBe(1))

    refreshDeferred.resolve(
      jsonResponse({
        access_token: 'a-fresh',
        refresh_token: 'a-ref-2',
        token_type: 'bearer',
        expires_in: 1800,
        user: alice,
      })
    )

    const [r1, r2] = await Promise.all([p1, p2])
    expect(r1.status).toBe(200)
    expect(r2.status).toBe(200)
    expect(refreshCalls).toBe(1)
    expect(authHeadersSeen).toEqual([
      'Bearer a-expired',
      'Bearer a-expired',
      'Bearer a-fresh',
      'Bearer a-fresh',
    ])
    const current = getAuthSession()
    expect(current?.accessToken).toBe('a-fresh')
    expect(current?.refreshToken).toBe('a-ref-2')
    expect(current?.sessionId).toBe(initial.sessionId)
    expect(current?.generation).toBe(initial.generation)
  })

  it('discards pending refresh and skips retry when user signs out before refresh resolves', async () => {
    const alice = makeUser('user-a', 'alice@example.com')
    setAuthSession({
      accessToken: 'a-expired',
      refreshToken: 'a-ref',
      expiresIn: 1800,
      user: alice,
    })

    const refreshDeferred = createDeferred<Response>()
    const expiredListener = vi.fn()
    window.addEventListener(AUTH_EXPIRED_EVENT, expiredListener)

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === '/api/v1/auth/refresh') {
        return refreshDeferred.promise
      }
      return jsonResponse({ detail: 'Expired' }, 401)
    })
    vi.stubGlobal('fetch', fetchMock)

    try {
      const pendingRequest = authFetch('/api/v1/repositories')
      await waitFor(() =>
        expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/refresh', expect.anything())
      )

      // User A signs out while refresh is still pending.
      clearAuthSession()
      expect(getAuthSession()).toBeNull()

      refreshDeferred.resolve(
        jsonResponse({
          access_token: 'a-fresh-should-discard',
          refresh_token: 'a-ref-should-discard',
          token_type: 'bearer',
          expires_in: 1800,
          user: alice,
        })
      )

      const resp = await pendingRequest
      expect(resp.status).toBe(401)
      // Must remain signed out and must NOT retry with the discarded token.
      expect(getAuthSession()).toBeNull()
      expect(fetchMock).toHaveBeenCalledTimes(2)
      expect(expiredListener).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener(AUTH_EXPIRED_EVENT, expiredListener)
    }
  })

  it('prevents pending User A refresh from overwriting User B session or retrying old request after account switch', async () => {
    const alice = makeUser('user-a', 'alice@example.com')
    const bob = makeUser('user-b', 'bob@example.com')
    setAuthSession({
      accessToken: 'a-expired',
      refreshToken: 'a-ref',
      expiresIn: 1800,
      user: alice,
    })

    const aliceRefreshDeferred = createDeferred<Response>()
    const bobRefreshDeferred = createDeferred<Response>()
    const protectedAuthHeaders: string[] = []
    const expiredListener = vi.fn()
    window.addEventListener(AUTH_EXPIRED_EVENT, expiredListener)

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/auth/refresh') {
        const body = JSON.parse(String(init?.body ?? '{}')) as { refresh_token?: string }
        if (body.refresh_token === 'a-ref') {
          return aliceRefreshDeferred.promise
        }
        return bobRefreshDeferred.promise
      }
      const auth = new Headers(init?.headers).get('Authorization') ?? ''
      protectedAuthHeaders.push(auth)
      if (auth === 'Bearer a-expired' || auth === 'Bearer b-expired') {
        return jsonResponse({ detail: 'Unauthorized' }, 401)
      }
      return jsonResponse({ owner: auth }, 200)
    })
    vi.stubGlobal('fetch', fetchMock)

    try {
      // 1. User A triggers a protected request that gets 401 -> pending refresh for A.
      const aliceOldRequest = authFetch('/api/v1/repositories')
      await waitFor(() =>
        expect(fetchMock).toHaveBeenCalledWith(
          '/api/v1/auth/refresh',
          expect.objectContaining({ body: JSON.stringify({ refresh_token: 'a-ref' }) })
        )
      )

      // 2. User A signs out and User B signs in BEFORE A's refresh completes.
      clearAuthSession()
      const bobSession = setAuthSession({
        accessToken: 'b-valid',
        refreshToken: 'b-ref',
        expiresIn: 1800,
        user: bob,
      })

      // 3. Even if User B's token later expires while A's dead refresh is still pending,
      //    B must get its own refresh flight without sharing A's stale promise.
      //    First verify A's delayed success resolves without touching B's storage or retrying.
      aliceRefreshDeferred.resolve(
        jsonResponse({
          access_token: 'a-hijack-token',
          refresh_token: 'a-hijack-ref',
          token_type: 'bearer',
          expires_in: 1800,
          user: alice,
        })
      )

      const aliceResp = await aliceOldRequest
      expect(aliceResp.status).toBe(401)
      expect(protectedAuthHeaders).toEqual(['Bearer a-expired'])
      expect(getAuthSession()?.user.id).toBe('user-b')
      expect(getAuthSession()?.accessToken).toBe('b-valid')
      expect(getAuthSession()?.sessionId).toBe(bobSession.sessionId)
      expect(expiredListener).not.toHaveBeenCalled()

      // 4. Subsequent request for User B sends User B's token cleanly.
      const bobResp = await authFetch('/api/v1/repositories')
      expect(bobResp.status).toBe(200)
      expect(protectedAuthHeaders).toEqual(['Bearer a-expired', 'Bearer b-valid'])

      // 5. Verify even a failed stale refresh cannot wipe User B's session.
      const bobNewSession = setAuthSession({
        accessToken: 'b-expired',
        refreshToken: 'b-ref-new',
        expiresIn: 1800,
        user: bob,
      })
      const failDeferred = createDeferred<Response>()
      fetchMock.mockImplementationOnce(async () => jsonResponse({ detail: 'Unauthorized' }, 401))
      fetchMock.mockImplementationOnce(async () => failDeferred.promise)

      const bobStaleReq = authFetch('/api/v1/agents/runs')
      await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(5))
      const charlie = makeUser('user-c', 'charlie@example.com')
      setAuthSession({
        accessToken: 'c-valid',
        refreshToken: 'c-ref',
        expiresIn: 1800,
        user: charlie,
      })
      failDeferred.resolve(jsonResponse({ detail: 'Refresh denied' }, 401))
      const staleBobResult = await bobStaleReq
      expect(staleBobResult.status).toBe(401)
      expect(getAuthSession()?.user.id).toBe('user-c')
      expect(getAuthSession()?.accessToken).toBe('c-valid')
      expect(getAuthSession()?.generation).not.toBe(bobNewSession.generation)
      expect(expiredListener).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener(AUTH_EXPIRED_EVENT, expiredListener)
    }
  })

  it('clears active session once on genuine refresh failure and enforces single retry limit on repeated 401', async () => {
    const alice = makeUser('user-a', 'alice@example.com')
    setAuthSession({
      accessToken: 'a-expired',
      refreshToken: 'a-ref',
      expiresIn: 1800,
      user: alice,
    })

    const expiredListener = vi.fn()
    window.addEventListener(AUTH_EXPIRED_EVENT, expiredListener)

    const fetchMock = vi
      .fn()
      // Scenario 1: refresh endpoint returns 401 -> clears session once, dispatches expired event
      .mockResolvedValueOnce(jsonResponse({ detail: 'Expired' }, 401))
      .mockResolvedValueOnce(jsonResponse({ detail: 'Refresh expired' }, 401))
    vi.stubGlobal('fetch', fetchMock)

    try {
      const failedRefreshResp = await authFetch('/api/v1/repositories')
      expect(failedRefreshResp.status).toBe(401)
      expect(getAuthSession()).toBeNull()
      expect(expiredListener).toHaveBeenCalledTimes(1)

      // Scenario 2: refresh succeeds once, but retry still returns 401 -> stops after 1 retry (no infinite loop)
      setAuthSession({
        accessToken: 'a-old',
        refreshToken: 'a-ref-ok',
        expiresIn: 1800,
        user: alice,
      })
      fetchMock
        .mockResolvedValueOnce(jsonResponse({ detail: 'Expired' }, 401))
        .mockResolvedValueOnce(
          jsonResponse({
            access_token: 'a-still-rejected',
            refresh_token: 'a-ref-2',
            token_type: 'bearer',
            expires_in: 1800,
            user: alice,
          })
        )
        .mockResolvedValueOnce(jsonResponse({ detail: 'Still rejected' }, 401))

      const retryRejectedResp = await authFetch('/api/v1/repositories')
      expect(retryRejectedResp.status).toBe(401)
      expect(fetchMock).toHaveBeenCalledTimes(5) // 2 from scenario 1 + 3 from scenario 2 (init, refresh, 1 retry)
      expect(getAuthSession()).toBeNull()
      expect(expiredListener).toHaveBeenCalledTimes(2)
    } finally {
      window.removeEventListener(AUTH_EXPIRED_EVENT, expiredListener)
    }
  })

  it('protects App session isolation across sign-out and sign-in while User A refresh is in flight', async () => {
    const alice = makeUser('user-a', 'alice@example.com')
    const bob = makeUser('user-b', 'bob@example.com')
    setAuthSession({
      accessToken: 'a-expired',
      refreshToken: 'a-ref',
      expiresIn: 1800,
      user: alice,
    })

    const aliceRefreshDeferred = createDeferred<Response>()
    const protectedAuthHeaders: string[] = []

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (url === '/api/v1/health') {
        return jsonResponse({
          status: 'ok',
          version: '1.0',
          environment: 'test',
          database: { status: 'connected' },
          ollama: { status: 'connected' },
          configuration: {
            llm_model: 'qwen2.5:3b',
            embedding_model: 'BAAI/bge-small-en-v1.5',
            max_file_size_kb: 500,
            max_repo_files: 5000,
            rag_top_k: 5,
          },
        })
      }
      if (url === '/api/v1/auth/me') {
        const auth = new Headers(init?.headers).get('Authorization') ?? ''
        if (auth === 'Bearer a-expired') {
          return jsonResponse({ detail: 'Expired' }, 401)
        }
        return jsonResponse(alice, 200)
      }
      if (url === '/api/v1/auth/login') {
        return jsonResponse({
          access_token: 'b-acc',
          refresh_token: 'b-ref',
          token_type: 'bearer',
          expires_in: 1800,
          user: bob,
        })
      }
      if (url === '/api/v1/auth/refresh') {
        return aliceRefreshDeferred.promise
      }
      const auth = new Headers(init?.headers).get('Authorization') ?? ''
      protectedAuthHeaders.push(auth)
      return jsonResponse([], 200)
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<App />)

    // App mounts with Alice's stored session -> triggers /api/v1/auth/me -> 401 -> starts A's refresh.
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/refresh', expect.anything())
    )

    // User A signs out cleanly in App header while A's refresh is still pending.
    fireEvent.click(screen.getByRole('button', { name: 'Sign Out' }))
    expect(screen.getByRole('heading', { name: 'Sign in to RepoMind' })).toBeTruthy()
    expect(getAuthSession()).toBeNull()

    // User B signs in via AuthPanel form.
    fireEvent.change(screen.getByLabelText('Email Address'), {
      target: { value: 'bob@example.com' },
    })
    fireEvent.change(screen.getByLabelText(/Password/), {
      target: { value: 'BobPassword123!' },
    })
    const signInButtons = screen.getAllByRole('button', { name: /Sign In/i })
    fireEvent.click(signInButtons[signInButtons.length - 1])

    await waitFor(() => expect(screen.getByText('bob@example.com')).toBeTruthy())

    // Now Alice's stale refresh finally finishes with Alice's fresh tokens.
    aliceRefreshDeferred.resolve(
      jsonResponse({
        access_token: 'a-fresh-stale',
        refresh_token: 'a-ref-stale',
        token_type: 'bearer',
        expires_in: 1800,
        user: alice,
      })
    )

    await Promise.resolve()
    await Promise.resolve()

    // Workspace and storage must remain strictly User B's; Alice's token never overwrites B or triggers a retry.
    // Wait until Bob's newly mounted workspace has actually issued protected requests (non-vacuous check).
    await waitFor(() => expect(protectedAuthHeaders.length).toBeGreaterThan(0))
    expect(screen.getByText('bob@example.com')).toBeTruthy()
    expect(screen.queryByText('alice@example.com')).toBeNull()
    expect(getAuthSession()?.user.id).toBe('user-b')
    expect(getAuthSession()?.accessToken).toBe('b-acc')
    expect(protectedAuthHeaders.every((hdr) => hdr === 'Bearer b-acc')).toBe(true)
    expect(protectedAuthHeaders).not.toContain('Bearer a-expired')
    expect(protectedAuthHeaders).not.toContain('Bearer a-fresh-stale')
  })

  it('synchronizes App UI on cross-tab sign-in, sign-out, account switch, and stale /auth/me', async () => {
    const alice = makeUser('user-a', 'alice@example.com')
    const bob = makeUser('user-b', 'bob@example.com')
    const aliceMeDeferred = createDeferred<Response>()

    const observedRequests: Array<{ url: string; auth: string }> = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const auth = new Headers(init?.headers).get('Authorization') ?? ''
      if (url === '/api/v1/health') {
        return jsonResponse({
          status: 'ok',
          version: '1.0',
          environment: 'test',
          database: { status: 'connected' },
          ollama: { status: 'connected' },
          configuration: {
            llm_model: 'qwen2.5:3b',
            embedding_model: 'BAAI/bge-small-en-v1.5',
            max_file_size_kb: 500,
            max_repo_files: 5000,
            rag_top_k: 5,
          },
        })
      }
      observedRequests.push({ url, auth })
      if (url === '/api/v1/auth/me') {
        return aliceMeDeferred.promise
      }
      return jsonResponse([], 200)
    })
    vi.stubGlobal('fetch', fetchMock)

    // 1. Tab A starts signed out (Login panel rendered).
    render(<App />)
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Sign in to RepoMind' })).toBeTruthy()
    )

    // 2. Another tab signs in as Alice -> storage event signs Tab A into Alice cleanly.
    window.localStorage.setItem(
      AUTH_STORAGE_KEY,
      JSON.stringify({
        accessToken: 'a-acc',
        refreshToken: 'a-ref',
        expiresIn: 1800,
        user: alice,
        sessionId: 'tab-b-sid-alice',
        generation: 1,
      })
    )
    window.dispatchEvent(new StorageEvent('storage', { key: AUTH_STORAGE_KEY }))
    await waitFor(() => expect(screen.getByText('alice@example.com')).toBeTruthy())

    // 3. Another tab switches account to Bob -> Tab A remounts workspace to Bob cleanly.
    window.localStorage.setItem(
      AUTH_STORAGE_KEY,
      JSON.stringify({
        accessToken: 'b-acc',
        refreshToken: 'b-ref',
        expiresIn: 1800,
        user: bob,
        sessionId: 'tab-b-sid-bob',
        generation: 2,
      })
    )
    window.dispatchEvent(new StorageEvent('storage', { key: AUTH_STORAGE_KEY }))
    await waitFor(() => expect(screen.getByText('bob@example.com')).toBeTruthy())
    expect(screen.queryByText('alice@example.com')).toBeNull()
    await waitFor(() =>
      expect(observedRequests.some((r) => r.auth === 'Bearer b-acc')).toBe(true)
    )

    // 4. Another tab signs out -> storage event clears Bob's UI and returns to AuthPanel with notice.
    window.localStorage.removeItem(AUTH_STORAGE_KEY)
    window.dispatchEvent(new StorageEvent('storage', { key: AUTH_STORAGE_KEY }))
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Sign in to RepoMind' })).toBeTruthy()
    )
    expect(screen.getByText(/Signed out in another browser tab/i)).toBeTruthy()
    expect(screen.queryByText('bob@example.com')).toBeNull()

    // Cleanup deferred promise cleanly
    aliceMeDeferred.resolve(jsonResponse(alice, 200))
  })
})

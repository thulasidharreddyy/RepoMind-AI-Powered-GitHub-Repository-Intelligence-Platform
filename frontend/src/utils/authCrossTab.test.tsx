import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { AUTH_STORAGE_KEY, AUTH_SYNC_EVENT } from '@/utils/authStorage'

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

async function loadIsolatedTabModules() {
  vi.resetModules()
  const storage = await import('@/utils/authStorage')
  const fetchMod = await import('@/utils/authFetch')
  const appMod = await import('@/App')
  return {
    storage,
    authFetch: fetchMod.authFetch,
    App: appMod.default,
  }
}

describe('Phase 9 cross-tab session isolation', () => {
  afterEach(() => {
    window.localStorage.clear()
    cleanup()
    vi.restoreAllMocks()
  })

  it('discards a successful response when another tab changed the session in flight', async () => {
    const tabA = await loadIsolatedTabModules()
    const tabB = await loadIsolatedTabModules()
    tabA.storage.setAuthSession({
      accessToken: 'a-token', refreshToken: 'a-ref', expiresIn: 1800,
      user: makeUser('a', 'alice@example.com'),
    })
    const deferred = createDeferred<Response>()
    const fetchMock = vi.fn(() => deferred.promise)
    vi.stubGlobal('fetch', fetchMock)
    try {
      const pending = tabA.authFetch('/api/v1/repositories')
      expect(fetchMock).toHaveBeenCalledTimes(1)
      tabB.storage.setAuthSession({
        accessToken: 'b-token', refreshToken: 'b-ref', expiresIn: 1800,
        user: makeUser('b', 'bob@example.com'),
      })
      deferred.resolve(jsonResponse([{ id: 'owned-by-a' }]))
      const result = await pending
      expect(result.status).toBe(401)
      expect(await result.text()).not.toContain('owned-by-a')
      expect(fetchMock).toHaveBeenCalledTimes(1)
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('Test A: rejects stale Tab A request without sending Tab B token and syncs App UI cleanly', async () => {
    const tabA = await loadIsolatedTabModules()
    const tabB = await loadIsolatedTabModules()

    const alice = makeUser('user-a', 'alice@example.com')
    const bob = makeUser('user-b', 'bob@example.com')

    // 1. Tab A authenticates as User A cleanly (without App polling interfering yet).
    const aliceSession = tabA.storage.setAuthSession({
      accessToken: 'a-token',
      refreshToken: 'a-ref',
      expiresIn: 1800,
      user: alice,
    })
    expect(tabA.storage.getAuthSession()?.sessionId).toBe(aliceSession.sessionId)

    // Mount Tab A App UI while Alice is signed in.
    const observedCalls: Array<{ url: string; auth: string }> = []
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
      observedCalls.push({ url, auth })
      if (url === '/api/v1/auth/me') {
        return jsonResponse(auth === 'Bearer b-token' ? bob : alice, 200)
      }
      return jsonResponse([], 200)
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<tabA.App />)
    await waitFor(() => expect(screen.getByText('alice@example.com')).toBeTruthy())
    await waitFor(() =>
      expect(observedCalls.some((c) => c.auth === 'Bearer a-token')).toBe(true)
    )

    const countBeforeSwitch = observedCalls.length
    const syncListener = vi.fn()
    window.addEventListener(AUTH_SYNC_EVENT, syncListener)

    try {
      // 2. Tab B authenticates as User B in separate module closure (overwriting shared localStorage, before any storage event).
      const bobSession = tabB.storage.setAuthSession({
        accessToken: 'b-token',
        refreshToken: 'b-ref',
        expiresIn: 1800,
        user: bob,
      })
      expect(bobSession.sessionId).not.toBe(aliceSession.sessionId)

      // 3. Before Tab A receives any storage event, Tab A attempts a protected request.
      const beforeSyncCallCount = observedCalls.length
      const staleAttemptResp = await tabA.authFetch('/api/v1/repositories')

      // 4. Stale attempt in Tab A is rejected cleanly with 401 and did NOT send Bob's token synchronously.
      expect(staleAttemptResp.status).toBe(401)
      expect(syncListener).toHaveBeenCalledTimes(1)
      expect(observedCalls[beforeSyncCallCount]?.auth).not.toBe('Bearer a-token')

      // 5. Tab A's App synchronized to User B cleanly (`alice@example.com` is gone, `bob@example.com` is visible)
      //    BEFORE Bob's freshly mounted workspace issues requests with Bearer b-token.
      await waitFor(() => expect(screen.getByText('bob@example.com')).toBeTruthy())
      expect(screen.queryByText('alice@example.com')).toBeNull()
      const postSwitchCalls = observedCalls.slice(countBeforeSwitch)
      expect(postSwitchCalls.length).toBeGreaterThan(0)
      expect(postSwitchCalls.every((c) => c.auth === 'Bearer b-token')).toBe(true)
      expect(postSwitchCalls.some((c) => c.auth === 'Bearer a-token')).toBe(false)
    } finally {
      window.removeEventListener(AUTH_SYNC_EVENT, syncListener)
    }
  })

  it('Test B: blocks stale requests with zero credentials sent when Tab B signs out', async () => {
    const tabA = await loadIsolatedTabModules()
    const tabB = await loadIsolatedTabModules()

    const alice = makeUser('user-a', 'alice@example.com')

    // 1. Both tabs begin with the same User A session.
    const shared = tabA.storage.setAuthSession({
      accessToken: 'a-token',
      refreshToken: 'a-ref',
      expiresIn: 1800,
      user: alice,
    })
    const hydratedInB = tabB.storage.getAuthSession()
    expect(hydratedInB?.sessionId).toBe(shared.sessionId)

    const observedAuthHeaders: string[] = []
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      observedAuthHeaders.push(new Headers(init?.headers).get('Authorization') ?? '')
      return jsonResponse([], 200)
    })
    vi.stubGlobal('fetch', fetchMock)

    // Sanity check: while active, Tab A attaches Bearer a-token cleanly.
    await tabA.authFetch('/api/v1/repositories')
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(observedAuthHeaders).toEqual(['Bearer a-token'])

    // 2. User signs out in Tab B.
    tabB.storage.clearAuthSession()
    expect(window.localStorage.getItem(AUTH_STORAGE_KEY)).toBeNull()

    // 3. Tab A attempts a protected request before receiving any UI event.
    const resp = await tabA.authFetch('/api/v1/repositories')

    // 4. Stale credential must NOT be sent and fetchMock receives zero additional calls.
    expect(resp.status).toBe(401)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(tabA.storage.getAuthSession()).toBeNull()
  })

  it('Test C: discards Tab A pending refresh when Tab B switches account without corrupting App or storage', async () => {
    const tabA = await loadIsolatedTabModules()
    const tabB = await loadIsolatedTabModules()

    const alice = makeUser('user-a', 'alice@example.com')
    const bob = makeUser('user-b', 'bob@example.com')

    tabA.storage.setAuthSession({
      accessToken: 'a-expired',
      refreshToken: 'a-ref',
      expiresIn: 1800,
      user: alice,
    })

    const aliceRefreshDeferred = createDeferred<Response>()
    const protectedRequests: Array<{ url: string; auth: string }> = []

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
      if (url === '/api/v1/auth/refresh') {
        return aliceRefreshDeferred.promise
      }
      protectedRequests.push({ url, auth })
      if (url === '/api/v1/auth/me' && auth === 'Bearer a-expired') {
        return jsonResponse({ detail: 'Expired' }, 401)
      }
      return jsonResponse([], 200)
    })
    vi.stubGlobal('fetch', fetchMock)

    // 1. Mount Tab A App -> triggers /api/v1/auth/me (401) -> starts Tab A refresh for User A.
    render(<tabA.App />)
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/refresh', expect.anything())
    )

    // 2. Tab B signs in as User B in separate module closure + delivers storage event to Tab A.
    const bobSession = tabB.storage.setAuthSession({
      accessToken: 'b-acc',
      refreshToken: 'b-ref',
      expiresIn: 1800,
      user: bob,
    })
    window.dispatchEvent(new StorageEvent('storage', { key: AUTH_STORAGE_KEY }))

    await waitFor(() => expect(screen.getByText('bob@example.com')).toBeTruthy())
    expect(screen.queryByText('alice@example.com')).toBeNull()

    // 3. Now Tab A's old refresh resolves with fresh tokens belonging to Alice.
    aliceRefreshDeferred.resolve(
      jsonResponse({
        access_token: 'a-stale-fresh',
        refresh_token: 'a-stale-ref',
        token_type: 'bearer',
        expires_in: 1800,
        user: alice,
      })
    )

    await Promise.resolve()
    await Promise.resolve()

    // 4 & 5. Storage still holds User B, App still shows User B, and Alice's old request was NEVER retried.
    const rawStored = JSON.parse(window.localStorage.getItem(AUTH_STORAGE_KEY) || '{}')
    expect(rawStored.user?.id).toBe('user-b')
    expect(rawStored.accessToken).toBe('b-acc')
    expect(rawStored.sessionId).toBe(bobSession.sessionId)
    expect(tabA.storage.getAuthSession()?.user.id).toBe('user-b')
    expect(screen.getByText('bob@example.com')).toBeTruthy()
    expect(screen.queryByText('alice@example.com')).toBeNull()

    await waitFor(() =>
      expect(protectedRequests.some((r) => r.auth === 'Bearer b-acc')).toBe(true)
    )
    expect(protectedRequests.some((r) => r.auth === 'Bearer a-stale-fresh')).toBe(false)
    expect(
      protectedRequests.filter((r) => r.url === '/api/v1/auth/me' && r.auth !== 'Bearer a-expired')
    ).toHaveLength(0)
  })
})

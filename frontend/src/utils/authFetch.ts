import {
  isAuthSessionCurrent,
  notifyAuthExpiredIfCurrent,
  resolveTabAuthSession,
  rotateAuthSessionIfCurrent,
  type ActiveAuthSession,
  type AuthUser,
} from '@/utils/authStorage'

interface ApiTokenPayload {
  access_token: string
  refresh_token: string
  expires_in: number
  user: AuthUser
}

type RefreshResult =
  | { status: 'refreshed'; session: ActiveAuthSession }
  | { status: 'failed' }
  | { status: 'stale' }

interface ActiveRefreshFlight {
  generation: number
  sessionId: string
  userId: string
  promise: Promise<RefreshResult>
}

let activeRefreshFlight: ActiveRefreshFlight | null = null

async function runTokenRefresh(initiatingSession: ActiveAuthSession): Promise<RefreshResult> {
  const {
    generation: expectedGeneration,
    sessionId: expectedSessionId,
    refreshToken,
    user: { id: expectedUserId },
  } = initiatingSession

  if (!isAuthSessionCurrent(expectedGeneration, expectedSessionId, expectedUserId)) {
    return { status: 'stale' }
  }

  if (
    activeRefreshFlight &&
    activeRefreshFlight.generation === expectedGeneration &&
    activeRefreshFlight.sessionId === expectedSessionId &&
    activeRefreshFlight.userId === expectedUserId
  ) {
    return activeRefreshFlight.promise
  }

  const currentFlight: ActiveRefreshFlight = {
    generation: expectedGeneration,
    sessionId: expectedSessionId,
    userId: expectedUserId,
    promise: Promise.resolve({ status: 'stale' }),
  }

  currentFlight.promise = (async (): Promise<RefreshResult> => {
    try {
      if (!isAuthSessionCurrent(expectedGeneration, expectedSessionId, expectedUserId)) {
        return { status: 'stale' }
      }

      const resp = await fetch('/api/v1/auth/refresh', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: refreshToken }),
      })

      // Session may have signed out or switched accounts while /refresh was in flight.
      if (!isAuthSessionCurrent(expectedGeneration, expectedSessionId, expectedUserId)) {
        return { status: 'stale' }
      }

      if (!resp.ok) {
        notifyAuthExpiredIfCurrent(expectedGeneration, expectedSessionId, expectedUserId)
        return { status: 'failed' }
      }

      const data = (await resp.json()) as ApiTokenPayload

      if (!isAuthSessionCurrent(expectedGeneration, expectedSessionId, expectedUserId)) {
        return { status: 'stale' }
      }

      const rotated = rotateAuthSessionIfCurrent(
        expectedGeneration,
        expectedSessionId,
        {
          accessToken: data.access_token,
          refreshToken: data.refresh_token,
          expiresIn: data.expires_in,
          user: data.user,
        },
        expectedUserId
      )
      if (!rotated) {
        return { status: 'stale' }
      }
      return { status: 'refreshed', session: rotated }
    } catch {
      if (!isAuthSessionCurrent(expectedGeneration, expectedSessionId, expectedUserId)) {
        return { status: 'stale' }
      }
      notifyAuthExpiredIfCurrent(expectedGeneration, expectedSessionId, expectedUserId)
      return { status: 'failed' }
    } finally {
      if (activeRefreshFlight === currentFlight) {
        activeRefreshFlight = null
      }
    }
  })()

  activeRefreshFlight = currentFlight
  return currentFlight.promise
}

function buildStaleSessionResponse(): Response {
  return new Response(
    JSON.stringify({ detail: 'Authentication session changed or ended in another tab.' }),
    {
      status: 401,
      headers: { 'Content-Type': 'application/json' },
    }
  )
}

/**
 * Authenticated `fetch` wrapper for protected RepoMind endpoints:
 * - Authoritatively reconciles tab identity against persisted `localStorage` before sending requests.
 * - Rejects cross-tab stale requests locally (`401`) without sending another user's or stale token.
 * - Captures initiating session generation + ID before issuing the request.
 * - Deduplicates concurrent 401 refresh retries only within the exact same active session.
 * - Discards stale refresh outputs or skipped retries whenever the user signs out or switches accounts.
 * - Preserves pass-through `fetch(input, init)` behavior when no session exists (unit tests / anon).
 */
export async function authFetch(
  input: RequestInfo | URL,
  init?: RequestInit
): Promise<Response> {
  const resolved = resolveTabAuthSession()
  if (resolved.status === 'conflict') {
    return buildStaleSessionResponse()
  }
  if (resolved.status === 'anon') {
    return fetch(input, init)
  }
  const initialSession = resolved.session

  const initGeneration = initialSession.generation
  const initSessionId = initialSession.sessionId
  const initUserId = initialSession.user.id
  const ownsResponse = () => isAuthSessionCurrent(initGeneration, initSessionId, initUserId)
  const discardStaleResponse = (response: Response) => {
    void response.body?.cancel().catch(() => {})
    return buildStaleSessionResponse()
  }

  const withBearer = (token: string): RequestInit => {
    const headers = new Headers(init?.headers)
    if (!headers.has('Authorization')) {
      headers.set('Authorization', `Bearer ${token}`)
    }
    return {
      ...init,
      headers,
    }
  }

  const response = await fetch(input, withBearer(initialSession.accessToken))
  if (!ownsResponse()) return discardStaleResponse(response)
  if (response.status !== 401) {
    return response
  }

  // Respect explicit abort requests without issuing a fallback refresh request.
  if (init?.signal?.aborted) {
    return response
  }

  // If the session already logged out or switched before the initial 401 came back, never refresh or retry.
  if (!isAuthSessionCurrent(initGeneration, initSessionId, initUserId)) {
    return response
  }

  const refreshResult = await runTokenRefresh(initialSession)
  if (refreshResult.status !== 'refreshed') {
    return response
  }

  // Re-verify ownership right before dispatching the single retry request.
  if (
    init?.signal?.aborted ||
    !isAuthSessionCurrent(initGeneration, initSessionId, initUserId) ||
    refreshResult.session.generation !== initGeneration ||
    refreshResult.session.sessionId !== initSessionId ||
    refreshResult.session.user.id !== initUserId
  ) {
    return response
  }

  const retriedHeaders = new Headers(init?.headers)
  retriedHeaders.set('Authorization', `Bearer ${refreshResult.session.accessToken}`)
  const retryResp = await fetch(input, {
    ...init,
    headers: retriedHeaders,
  })
  if (!ownsResponse()) return discardStaleResponse(retryResp)
  if (retryResp.status === 401) {
    notifyAuthExpiredIfCurrent(initGeneration, initSessionId, initUserId)
  }
  return retryResp
}

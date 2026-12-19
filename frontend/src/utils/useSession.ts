import { useCallback, useLayoutEffect, useState } from 'react'
import {
  AUTH_EXPIRED_EVENT,
  AUTH_STORAGE_KEY,
  AUTH_SYNC_EVENT,
  clearAuthSession,
  isAuthSessionCurrent,
  syncTabAuthSession,
  type ActiveAuthSession,
  type AuthSession,
} from './authStorage'
import { authFetch } from './authFetch'

export type Identity = Pick<ActiveAuthSession, 'generation' | 'sessionId' | 'user'>
export const current = (s: Identity) => isAuthSessionCurrent(s.generation, s.sessionId, s.user.id)
export const identityKey = (s: Identity) => JSON.stringify([s.user.id, s.sessionId, s.generation])

// Check ownership both before dispatch and after decoding, including ignored aborts.
export async function sessionRead<T>(
  session: Identity,
  path: string,
  signal: AbortSignal,
): Promise<T> {
  function check() {
    if (signal.aborted || !current(session)) throw new DOMException('Session changed', 'AbortError')
  }
  check()
  const response = await authFetch(path, { signal })
  check()
  if (!response.ok) throw new Error('Session verification failed')
  const data = await response.json()
  check()
  return data
}

function readIdentity(): Identity | null {
  const active = syncTabAuthSession()
  if (!active) return null
  const { user, generation, sessionId } = active
  return { user, generation, sessionId }
}

interface State {
  session: Identity | null
  source: 'startup' | 'external' | 'login'
  notice?: string
}

export function useSession() {
  const [state, set] = useState<State>(() => ({ session: readIdentity(), source: 'startup' }))
  const signOut = useCallback(
    (notice?: string) => {
      if (!state.session || !current(state.session)) return
      clearAuthSession()
      set({ session: null, source: 'startup', notice })
    },
    [state.session],
  )

  useLayoutEffect(() => {
    const sync = () => {
      const session = readIdentity()
      set((prev) => {
        if (session && prev.session && identityKey(session) === identityKey(prev.session))
          return prev
        if (!session && !prev.session) return prev
        return {
          session,
          source: 'external',
          notice: session ? undefined : 'Signed out in another browser tab. Please sign in again.',
        }
      })
    }
    const storage = (e: StorageEvent) => {
      if (e.key === null || e.key === AUTH_STORAGE_KEY) sync()
    }
    const expired = (e: Event) => {
      const detail = (e as CustomEvent<Partial<Identity>>).detail
      const active = syncTabAuthSession()
      if (active) {
        if (active.sessionId !== detail?.sessionId || active.generation !== detail.generation) {
          sync()
          return
        }
        clearAuthSession()
      }
      set({
        session: null,
        source: 'startup',
        notice: 'Your session expired. Please sign in again.',
      })
    }
    window.addEventListener('storage', storage)
    window.addEventListener(AUTH_SYNC_EVENT, sync)
    window.addEventListener(AUTH_EXPIRED_EVENT, expired)
    return () => {
      window.removeEventListener('storage', storage)
      window.removeEventListener(AUTH_SYNC_EVENT, sync)
      window.removeEventListener(AUTH_EXPIRED_EVENT, expired)
    }
  }, [])

  function authenticated(saved: AuthSession) {
    if (!saved.sessionId || !saved.generation) return
    const session = { sessionId: saved.sessionId, generation: saved.generation, user: saved.user }
    if (current(session)) set({ session, source: 'login' })
  }
  return { ...state, authenticated, signOut }
}

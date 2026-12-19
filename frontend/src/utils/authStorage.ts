/**
 * Phase 9 Auth Session Storage Utilities
 * Manages persisted JWT access/refresh tokens in `localStorage` while enforcing
 * strict per-tab active session identity and cross-tab reconciliation.
 */

export interface AuthUser {
  id: string
  email: string
  full_name?: string | null
  is_active: boolean
  created_at: string
  updated_at?: string | null
}

export interface AuthSession {
  accessToken: string
  refreshToken: string
  expiresIn: number
  user: AuthUser
  sessionId?: string
  generation?: number
}

export interface ActiveAuthSession extends AuthSession {
  sessionId: string
  generation: number
}

export type TabSessionResolution =
  | { status: 'ok'; session: ActiveAuthSession }
  | { status: 'anon' }
  | { status: 'conflict' }

export const AUTH_STORAGE_KEY = 'repomind.auth.session'
export const AUTH_EXPIRED_EVENT = 'repomind:auth-expired'
export const AUTH_SYNC_EVENT = 'repomind:auth-sync'

let tabGeneration = 0
let tabSessionId: string | null = null
let tabUserId: string | null = null
let tabHasInitialized = false
let syncEventDispatching = false

function createSessionId(generation: number): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  const randA = Math.random().toString(36).slice(2, 10)
  const randB = Math.random().toString(36).slice(2, 10)
  return `${generation}-${Date.now()}-${randA}-${randB}`
}

function safeGetStorage(): Storage | null {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      return window.localStorage
    }
  } catch {
    return null
  }
  return null
}

function writeStorageSession(session: ActiveAuthSession): void {
  const storage = safeGetStorage()
  if (!storage) return
  try {
    storage.setItem(AUTH_STORAGE_KEY, JSON.stringify(session))
  } catch {
    // Ignore storage quota errors cleanly
  }
}

function readRawStorageSession(): {
  session: AuthSession
  needsIdentityPersist: boolean
} | null {
  const storage = safeGetStorage()
  if (!storage) return null
  try {
    const raw = storage.getItem(AUTH_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<AuthSession>
    if (
      typeof parsed?.accessToken !== 'string' ||
      typeof parsed?.refreshToken !== 'string' ||
      !parsed.user?.id ||
      !parsed.user?.email
    ) {
      storage.removeItem(AUTH_STORAGE_KEY)
      return null
    }
    const hasSessionId =
      typeof parsed.sessionId === 'string' && parsed.sessionId.trim().length > 0
    return {
      session: {
        accessToken: parsed.accessToken,
        refreshToken: parsed.refreshToken,
        expiresIn: typeof parsed.expiresIn === 'number' ? parsed.expiresIn : 1800,
        user: parsed.user as AuthUser,
        sessionId: hasSessionId ? parsed.sessionId : undefined,
        generation:
          typeof parsed.generation === 'number' &&
          Number.isFinite(parsed.generation) &&
          parsed.generation > 0
            ? parsed.generation
            : undefined,
      },
      needsIdentityPersist: !hasSessionId,
    }
  } catch {
    storage.removeItem(AUTH_STORAGE_KEY)
    return null
  }
}

function dispatchAuthSyncEvent(): void {
  if (
    syncEventDispatching ||
    typeof window === 'undefined' ||
    typeof window.dispatchEvent !== 'function'
  ) {
    return
  }
  syncEventDispatching = true
  try {
    window.dispatchEvent(new CustomEvent(AUTH_SYNC_EVENT))
  } finally {
    syncEventDispatching = false
  }
}

function adoptPersistedSession(
  parsed: AuthSession,
  needsIdentityPersist: boolean
): ActiveAuthSession {
  tabGeneration += 1
  const resolvedSessionId = parsed.sessionId || createSessionId(tabGeneration)
  tabSessionId = resolvedSessionId
  tabUserId = parsed.user.id
  tabHasInitialized = true

  const active: ActiveAuthSession = {
    accessToken: parsed.accessToken,
    refreshToken: parsed.refreshToken,
    expiresIn: parsed.expiresIn,
    user: parsed.user,
    sessionId: resolvedSessionId,
    generation: tabGeneration,
  }
  if (needsIdentityPersist) {
    writeStorageSession(active)
  }
  return active
}

function invalidateStaleTabSession(): void {
  tabGeneration += 1
  tabSessionId = null
  tabUserId = null
  tabHasInitialized = true
}

/**
 * Authoritative pre-request check reconciling this tab's active in-memory identity
 * against persisted `localStorage`. Never returns credentials owned by another tab's
 * newer or switched session; rejects mismatches and signals tab synchronization.
 */
export function resolveTabAuthSession(): TabSessionResolution {
  const entry = readRawStorageSession()

  if (!tabHasInitialized) {
    if (!entry) {
      return { status: 'anon' }
    }
    return {
      status: 'ok',
      session: adoptPersistedSession(entry.session, entry.needsIdentityPersist),
    }
  }

  // Tab has already initialized an explicit identity (`tabSessionId` or signed-out `null`).
  if (tabSessionId === null) {
    if (!entry) {
      return { status: 'anon' }
    }
    // Another tab signed in while this tab still considers itself signed out.
    dispatchAuthSyncEvent()
    return { status: 'conflict' }
  }

  // Active authenticated session in this tab: persisted storage must match exact session & user.
  if (
    !entry ||
    !entry.session.sessionId ||
    entry.session.sessionId !== tabSessionId ||
    entry.session.user.id !== tabUserId
  ) {
    invalidateStaleTabSession()
    dispatchAuthSyncEvent()
    return { status: 'conflict' }
  }

  return {
    status: 'ok',
    session: {
      accessToken: entry.session.accessToken,
      refreshToken: entry.session.refreshToken,
      expiresIn: entry.session.expiresIn,
      user: entry.session.user,
      sessionId: tabSessionId,
      generation: tabGeneration,
    },
  }
}

/**
 * Read the current session ONLY if it belongs to this tab's active identity (or initial hydration).
 * Returns `null` and triggers synchronization if another tab changed or cleared storage.
 */
export function getAuthSession(): ActiveAuthSession | null {
  const resolution = resolveTabAuthSession()
  return resolution.status === 'ok' ? resolution.session : null
}

/**
 * Explicitly synchronize this tab's in-memory session state (generation, sessionId, userId)
 * with current `localStorage` (used on App startup and cross-tab sync events).
 */
export function syncTabAuthSession(): ActiveAuthSession | null {
  const entry = readRawStorageSession()
  if (!entry) {
    if (!tabHasInitialized || tabSessionId !== null || tabUserId !== null) {
      tabGeneration += 1
    }
    tabSessionId = null
    tabUserId = null
    tabHasInitialized = true
    return null
  }

  if (
    tabHasInitialized &&
    tabSessionId !== null &&
    entry.session.sessionId === tabSessionId &&
    entry.session.user.id === tabUserId
  ) {
    return {
      accessToken: entry.session.accessToken,
      refreshToken: entry.session.refreshToken,
      expiresIn: entry.session.expiresIn,
      user: entry.session.user,
      sessionId: tabSessionId,
      generation: tabGeneration,
    }
  }

  return adoptPersistedSession(entry.session, entry.needsIdentityPersist)
}

export function setAuthSession(session: AuthSession): ActiveAuthSession {
  tabGeneration += 1
  const generation = tabGeneration
  const sessionId = createSessionId(generation)
  tabSessionId = sessionId
  tabUserId = session.user.id
  tabHasInitialized = true

  const active: ActiveAuthSession = {
    accessToken: session.accessToken,
    refreshToken: session.refreshToken,
    expiresIn: typeof session.expiresIn === 'number' ? session.expiresIn : 1800,
    user: session.user,
    sessionId,
    generation,
  }
  writeStorageSession(active)
  return active
}

export function clearAuthSession(): void {
  tabGeneration += 1
  tabSessionId = null
  tabUserId = null
  tabHasInitialized = true
  const storage = safeGetStorage()
  if (!storage) return
  try {
    storage.removeItem(AUTH_STORAGE_KEY)
  } catch {
    // Ignore storage access errors cleanly
  }
}

export function isAuthSessionCurrent(
  expectedGeneration: number,
  expectedSessionId: string,
  expectedUserId?: string
): boolean {
  if (
    !tabHasInitialized ||
    !expectedSessionId ||
    tabSessionId === null ||
    tabGeneration !== expectedGeneration ||
    tabSessionId !== expectedSessionId
  ) {
    return false
  }
  if (expectedUserId !== undefined && tabUserId !== expectedUserId) {
    return false
  }
  const entry = readRawStorageSession()
  if (!entry || !entry.session.sessionId) {
    invalidateStaleTabSession()
    dispatchAuthSyncEvent()
    return false
  }
  if (
    entry.session.sessionId !== expectedSessionId ||
    (expectedUserId !== undefined && entry.session.user.id !== expectedUserId)
  ) {
    invalidateStaleTabSession()
    dispatchAuthSyncEvent()
    return false
  }
  return true
}

export function rotateAuthSessionIfCurrent(
  expectedGeneration: number,
  expectedSessionId: string,
  updated: Omit<AuthSession, 'sessionId' | 'generation'>,
  expectedUserId?: string
): ActiveAuthSession | null {
  const ownerId = expectedUserId ?? updated.user.id
  if (!isAuthSessionCurrent(expectedGeneration, expectedSessionId, ownerId)) {
    return null
  }
  if (updated.user.id !== ownerId) {
    return null
  }
  const rotated: ActiveAuthSession = {
    accessToken: updated.accessToken,
    refreshToken: updated.refreshToken,
    expiresIn: typeof updated.expiresIn === 'number' ? updated.expiresIn : 1800,
    user: updated.user,
    sessionId: expectedSessionId,
    generation: expectedGeneration,
  }
  writeStorageSession(rotated)
  return rotated
}

export function notifyAuthExpiredIfCurrent(
  expectedGeneration: number,
  expectedSessionId: string,
  expectedUserId?: string
): boolean {
  if (!isAuthSessionCurrent(expectedGeneration, expectedSessionId, expectedUserId)) {
    return false
  }
  clearAuthSession()
  if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
    window.dispatchEvent(
      new CustomEvent(AUTH_EXPIRED_EVENT, {
        detail: { generation: expectedGeneration, sessionId: expectedSessionId },
      })
    )
  }
  return true
}

export function notifyAuthExpired(): void {
  clearAuthSession()
  if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
    window.dispatchEvent(new CustomEvent(AUTH_EXPIRED_EVENT))
  }
}

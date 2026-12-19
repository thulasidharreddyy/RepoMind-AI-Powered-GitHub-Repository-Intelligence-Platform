import { lazy, Suspense, useEffect, useLayoutEffect, useState } from 'react'
import {
  BrowserRouter,
  Navigate,
  Outlet,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from 'react-router-dom'
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query'
import { MotionConfig } from 'motion/react'
import { usePreferences } from './utils/usePreferences'
import { identityKey, sessionRead, useSession } from './utils/useSession'
import type { AuthUser } from './utils/authStorage'
import { Dashboard, Connect, Overview } from './repositories/Pages'
import './repositories/styles.css'
import { Access, Landing, Missing, Settings, Shell } from './Foundation'

const VisualizationPage = lazy(() => import('./visualization/VisualizationPage'))
const AgentPage = lazy(() => import('./agents/AgentPage'))
const ChatPage = lazy(() => import('./chat/ChatPage'))
const CodeExplorer = lazy(() => import('./code/CodeExplorer'))
const ComparisonPage = lazy(() => import('./comparison/ComparisonPage'))
const Workspace = lazy(() => import('./Workspace'))
type Account = ReturnType<typeof useSession>
type Preferences = ReturnType<typeof usePreferences>

function RoutesForSession({ account, prefs }: { account: Account; prefs: Preferences }) {
  const { session, source, signOut } = account
  const { pathname, search, state } = useLocation()
  const navigate = useNavigate()
  const publicEntry = ['/', '/login', '/register'].includes(pathname)
  const verifying = !!session && (source === 'startup' || (source === 'external' && !publicEntry))
  const profile = useQuery({
    queryKey: ['profile'],
    enabled: verifying,
    staleTime: Infinity,
    queryFn: async ({ signal }) => {
      if (!session) throw new Error('Missing session')
      const user = await sessionRead<AuthUser>(session, '/api/v1/auth/me', signal)
      if (user.id !== session.user.id || !user.is_active) throw new Error('Invalid profile')
      return user
    },
  })

  // Public tabs can resume a new account without mounting the private workspace.
  // A protected deep link still requires its own successful profile check.
  const resume = useQuery({
    queryKey: ['resume-count'],
    enabled: !!session && source === 'external' && pathname === '/' && !profile.data,
    queryFn: async ({ signal }) => {
      if (!session) throw new Error('Missing session')
      const repos = await sessionRead<unknown[]>(session, '/api/v1/repositories', signal)
      return repos.length
    },
  })
  useEffect(() => {
    if (verifying && profile.isError)
      signOut('Could not verify your session. Please sign in again.')
  }, [verifying, profile.isError, signOut])

  useLayoutEffect(() => {
    if (window.scrollY) window.scrollTo(0, 0)
    document.getElementById('content')?.focus({ preventScroll: true })
  }, [pathname, profile.isSuccess])

  function logout() {
    signOut()
    navigate('/login', { replace: true })
  }

  if (verifying && !profile.data)
    return (
      <div className="verification">
        <p role="status">Verifying authentication session…</p>
        <button className="action" onClick={logout}>
          Sign Out
        </button>
      </div>
    )

  // Only a server-issued login/registration profile or /me can open private routes.
  const user = profile.data ?? (source === 'login' ? session?.user : undefined)
  const headerUser = user ?? (pathname === '/' && resume.isSuccess ? session?.user : undefined)
  const from = state?.from
  const target =
    typeof from === 'string' &&
    /^\/(?:settings|dashboard|workspace|history|compare|repositories\/[^/?#]+(?:\/(?:code|chat|agents|docs|security|visualization|dependencies))?)(?:\?[^#]*)?$/.test(from) &&
    !from.includes('\\')
      ? from
      : '/dashboard'
  const gate =
    session && user ? <Outlet /> : <Navigate to="/login" state={{ from: pathname + search }} replace />
  const access = (mode: 'login' | 'register') =>
    session ? (
      <Navigate to={source === 'external' ? '/' : target} replace />
    ) : (
      <Access key={mode} mode={mode} account={account} />
    )

  return (
    <Routes>
      <Route
        element={
          <Shell
            {...{ prefs, logout }}
            user={headerUser}
            signedIn={!!session}
            workspace={!publicEntry && !!user}
          />
        }
      >
        <Route
          index
          element={<Landing signedIn={!!session} count={resume.data} notice={account.notice} />}
        />
        <Route path="login" element={access('login')} />
        <Route path="register" element={access('register')} />
        <Route element={gate}>
          {['visualization', 'dependencies'].map((view) => (
            <Route
              key={view}
              path={'repositories/:repoId/' + view}
              element={
                <Suspense fallback={<p role="status">Loading architecture…</p>}>
                  {session && <VisualizationPage key={pathname} session={session} />}
                </Suspense>
              }
            />
          ))}
          {['agents', 'docs', 'security'].map((view) => (
            <Route
              key={view}
              path={'repositories/:repoId/' + view}
              element={
                <Suspense fallback={<p role="status">Loading specialist workspace…</p>}>
                  <AgentPage key={pathname} />
                </Suspense>
              }
            />
          ))}
          <Route
            path="repositories/:repoId/chat"
            element={
              <Suspense fallback={<p role="status">Loading chat…</p>}>
                <ChatPage key={pathname} />
              </Suspense>
            }
          />
          <Route
            path="history"
            element={
              <Suspense fallback={<p role="status">Loading history…</p>}>
                <ChatPage />
              </Suspense>
            }
          />
          <Route
            path="compare"
            element={
              <Suspense fallback={<p role="status">Loading comparison…</p>}>
                {session && <ComparisonPage session={session} />}
              </Suspense>
            }
          />
          <Route
            path="repositories/:repoId/code"
            element={
              <Suspense fallback={<p role="status">Loading Code Explorer…</p>}>
                {session && <CodeExplorer key={pathname} session={session} />}
              </Suspense>
            }
          />
          <Route path="dashboard" element={session && <Dashboard session={session} />} />
          <Route path="repositories/new" element={session && <Connect session={session} />} />
          <Route
            path="repositories/:repoId"
            element={session && <Overview key={pathname} session={session} />}
          />
          <Route
            path="workspace"
            element={
              <Suspense fallback={<p role="status">Loading workspace…</p>}>
                {session && <Workspace session={session} />}
              </Suspense>
            }
          />
          <Route path="settings" element={user ? <Settings {...{ user, prefs, logout }} /> : null} />
        </Route>
        <Route path="*" element={<Missing />} />
      </Route>
    </Routes>
  )
}

function Scope({ account, prefs }: { account: Account; prefs: Preferences }) {
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { retry: false, refetchOnWindowFocus: false },
          mutations: { retry: false, networkMode: 'always' },
        },
      }),
  )
  useLayoutEffect(() => () => client.clear(), [client])
  return (
    <QueryClientProvider client={client}>
      <RoutesForSession account={account} prefs={prefs} />
    </QueryClientProvider>
  )
}

export default function App() {
  const account = useSession()
  const prefs = usePreferences()
  return (
    <MotionConfig reducedMotion={prefs.reduce ? 'always' : 'user'}>
      <BrowserRouter>
        <Scope
          key={account.session ? identityKey(account.session) : 'public'}
          account={account}
          prefs={prefs}
        />
      </BrowserRouter>
    </MotionConfig>
  )
}

import { useLayoutEffect, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import {
  ArrowRight,
  ArrowUpRight,
  Bot,
  Braces,
  GitCompare,
  LayoutDashboard,
  LogOut,
  MessageSquareText,
  Moon,
  Network,
  PanelLeft,
  RefreshCw,
  Settings as Cog,
  Sun,
  X,
} from 'lucide-react'
import { Footer } from './Creator'
import AuthPanel from './components/AuthPanel'
import { Logo, Terrain } from './components/Brand'
import type { AuthUser } from './utils/authStorage'
import type { useSession } from './utils/useSession'
import type { usePreferences } from './utils/usePreferences'

type Preferences = ReturnType<typeof usePreferences>
type Profile = { user: AuthUser; prefs: Preferences; logout: () => void }

interface HealthData {
  status: string
  version: string
  environment: string
  database: { status: string }
  ollama: { status: string }
  configuration: Record<string, string | number>
}

function Health({ compact = false }: { compact?: boolean }) {
  const { data, isFetching, isError, refetch } = useQuery<HealthData>({
    queryKey: ['service-health'],
    staleTime: 30000,
    queryFn: async ({ signal }) => {
      const response = await fetch('/api/v1/health', { signal })
      if (!response.ok) throw new Error('Service unavailable')
      const value = await response.json()
      if (!value?.database?.status || !value.ollama?.status)
        throw new Error('Missing health information')
      return value
    },
  })
  return (
    <div className="health">
      <div role="status">
        <i data-ok={!isError && data?.status === 'ok'} />
        {isFetching ? 'Checking services…' : isError ? 'API unavailable' : 'API · ' + data?.status}
        <button disabled={isFetching} aria-label="Refresh service health" onClick={() => refetch()}>
          <RefreshCw size={15} />
        </button>
      </div>
      {!compact && data && !isError && (
        <dl>
          {Object.entries({
            'API version': data.version,
            Environment: data.environment,
            Database: data.database.status,
            Ollama: data.ollama.status,
            ...data.configuration,
          }).map(([key, value]) => (
            <div key={key}>
              <dt>{key.replace(/_/g, ' ')}</dt>
              <dd>{value}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  )
}

function Navigation() {
  return (
    <nav aria-label="Workspace">
      <NavLink to="/dashboard">
        <LayoutDashboard />
        Workspace
      </NavLink>
      <NavLink to="/workspace">
        <Braces />
        All tools
      </NavLink>
      <NavLink to="/history">
        <MessageSquareText />
        History
      </NavLink>
      <NavLink to="/compare">
        <GitCompare />
        Compare
      </NavLink>
      <NavLink to="/settings">
        <Cog />
        Settings
      </NavLink>
    </nav>
  )
}

export function Shell({
  prefs,
  user,
  logout,
  workspace,
  signedIn,
}: Omit<Profile, 'user'> & {
  user?: AuthUser
  workspace: boolean
  signedIn: boolean
}) {
  const { pathname } = useLocation()
  const [open, toggle] = useState(false)
  const reduce = useReducedMotion() || prefs.reduce
  useLayoutEffect(() => {
    toggle(false)
  }, [pathname])
  return (
    <div
      className="rm"
      onKeyDown={(e) => {
        if (e.key === 'Escape' && open) {
          toggle(false)
          document.getElementById('menu-button')?.focus()
        }
      }}
    >
      <a className="skip" href="#content">
        Skip to content
      </a>
      <header className="mast">
        <Link className="wordmark" to="/">
          <Logo />
          RepoMind
        </Link>
        {workspace && (
          <motion.button
            id="menu-button"
            aria-expanded={open}
            aria-label="Workspace navigation"
            whileTap={reduce ? undefined : { scale: 0.96 }}
            onClick={() => toggle(!open)}
          >
            {open ? <X /> : <PanelLeft />}
          </motion.button>
        )}
        <div className="mast-actions">
          <motion.button
            className="theme-button"
            whileHover={reduce ? undefined : { y: -2 }}
            aria-label={prefs.dark ? 'Use light theme' : 'Use dark theme'}
            onClick={() => prefs.setDark(!prefs.dark)}
          >
            {prefs.dark ? <Sun /> : <Moon />}
          </motion.button>
          {user && <span className="identity">{user.email}</span>}
          {signedIn ? (
            <button className="quiet" onClick={logout}>
              <LogOut />
              Sign Out
            </button>
          ) : (
            pathname === '/' && (
              <>
                <Link to="/login">Sign in</Link>
                <Link className="action" to="/register">
                  Get started <ArrowUpRight />
                </Link>
              </>
            )
          )}
        </div>
      </header>
      <AnimatePresence initial={false}>
        {workspace && open && (
          <motion.div
            className="mobile-nav"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: reduce ? 0 : 0.14 }}
            onClick={() => toggle(false)}
          >
            <Navigation />
          </motion.div>
        )}
      </AnimatePresence>
      <div className={workspace ? 'frame' : ''}>
        {workspace && (
          <aside>
            <div className="eyebrow">Navigation</div>
            <Navigation />
          </aside>
        )}
        <motion.main
          id="content"
          tabIndex={-1}
          key={pathname}
          initial={reduce ? false : { opacity: 0.65, y: 5 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: reduce ? 0 : 0.2 }}
        >
          <Outlet />
        </motion.main>
      </div>
      <Footer />
    </div>
  )
}

const features = [
  [
    Braces,
    'Explore source',
    'Follow the file tree from repository structure to individual lines of code.',
  ],
  [
    MessageSquareText,
    'Ask about code',
    'Trace an answer back to the source snippets that informed it.',
  ],
  [Bot, 'Run specialists', 'Inspect workflow steps, evidence and uncertainty in each review.'],
  [
    GitCompare,
    'Compare repositories',
    'Review two codebases side by side with sources attributed to each.',
  ],
  [
    Network,
    'Map dependencies',
    'Follow imports, inspect cycles and explore architecture diagrams.',
  ],
] as const

export function Landing({
  signedIn,
  count,
  notice,
}: {
  signedIn: boolean
  count?: number
  notice?: string
}) {
  return (
    <div className="landing">
      {notice && <p role="status">{notice}</p>}
      <section className="masthead">
        <Terrain />
        <div className="pitch">
          <div className="eyebrow">
            <i /> GitHub repository intelligence
          </div>
          <h1>
            Understand
            <br />
            the <em>codebase.</em>
          </h1>
          <p>Explore dependencies, ask questions and check the evidence in your source code.</p>
          <div className="launch">
            <Link className="action" to={signedIn ? '/dashboard' : '/register'}>
              {signedIn ? 'Open workspace' : 'Create account'}
              <ArrowRight />
            </Link>
            {signedIn ? (
              count !== undefined && <span>{count} connected</span>
            ) : (
              <h2>
                <Link to="/login">Sign in to RepoMind</Link>
              </h2>
            )}
          </div>
        </div>
      </section>
      <div className="feature-title">
        <h2>Inside the workspace</h2>
        <Health compact />
      </div>
      <div className="features">
        {features.map(([Icon, title, body]) => (
          <section key={title}>
            <Icon />
            <h3>{title}</h3>
            <p>{body}</p>
          </section>
        ))}
      </div>
    </div>
  )
}

export function Access({
  mode,
  account,
}: {
  mode: 'login' | 'register'
  account: ReturnType<typeof useSession>
}) {
  const navigate = useNavigate()
  const { state } = useLocation()
  return (
    <div className="entry">
      <div className="artwork" aria-hidden="true">
        <div className="eyebrow">Repository intelligence</div>
        <p>
          From code
          <br />
          to <em>context.</em>
        </p>
        <Terrain />
      </div>
      <AuthPanel
        routeMode={mode}
        changeRoute={(next) => navigate('/' + next, { state })}
        sessionNotice={account.notice}
        onAuthenticated={account.authenticated}
      />
    </div>
  )
}

export function Settings({ user, prefs, logout }: Profile) {
  const os = useReducedMotion()
  return (
    <div className="preferences">
      <h1>Settings</h1>
      <section>
        <h2>Account</h2>
        {user.full_name && <p>{user.full_name}</p>}
        <p>{user.email}</p>
        <button className="quiet" onClick={logout}>
          <LogOut />
          Sign Out
        </button>
      </section>
      <section>
        <h2>Appearance</h2>
        <p>Preferences are saved in this browser.</p>
        <label>
          Theme
          <select
            value={prefs.dark ? 'dark' : 'light'}
            onChange={(e) => prefs.setDark(e.target.value === 'dark')}
          >
            <option value="dark">Dark</option>
            <option value="light">Light</option>
          </select>
        </label>
        <label>
          Reduce motion
          <input
            type="checkbox"
            checked={prefs.reduce}
            onChange={(e) => prefs.setReduce(e.target.checked)}
          />
        </label>
        <small>
          {os ? 'Reduced motion is enabled by your device.' : 'Device preferences always apply.'}
        </small>
      </section>
      <section>
        <h2>Service health</h2>
        <Health />
      </section>
    </div>
  )
}

export function Missing() {
  return (
    <div className="missing">
      <div className="eyebrow">404</div>
      <h1>Page not found</h1>
      <Link className="action" to="/">
        Return home <ArrowRight />
      </Link>
    </div>
  )
}

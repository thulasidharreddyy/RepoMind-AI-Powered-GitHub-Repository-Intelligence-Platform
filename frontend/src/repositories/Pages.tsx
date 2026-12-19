import { useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowRight,
  ArrowUpRight,
  GitBranch,
  FolderGit2,
  Lock,
  Search,
  Plus,
  RefreshCw,
  Braces,
  MessageSquareText,
  Bot,
  GitCompare,
  Network,
} from 'lucide-react'
import { motion, useReducedMotion } from 'motion/react'
import { Terrain } from '../components/Brand'
import { Creator } from '../Creator'
import { current, type Identity } from '../utils/useSession'
import { busy, repoPath, request, useLifetime, useRepositories, type Repository } from './api'

export function State({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div className="repository-state" role="status">
      <FolderGit2 />
      <h2>{title}</h2>
      {children}
    </div>
  )
}
const date = (s: string) =>
  new Date(s).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
export function Dashboard({ session }: { session: Identity }) {
  const query = useRepositories(session),
    [filter, setFilter] = useState('')
  const repos = query.data ?? [],
    found = repos.filter((r) => r.full_name.toLowerCase().includes(filter.toLowerCase()))
  const latest = [...repos].sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0]
  return (
    <div className="repository-page">
      <div className="page-heading">
        <div>
          <div className="eyebrow">Your engineering workspace</div>
          <h1>Workspace</h1>
        </div>
        <Link className="action" to="/repositories/new">
          <Plus />
          Connect repository
        </Link>
      </div>
      {query.isPending ? (
        <State title="Loading repositories…" />
      ) : query.isError ? (
        <State title="Repositories unavailable">
          <p>{query.error.message}</p>
          <button onClick={() => query.refetch()}>Try again</button>
        </State>
      ) : (
        <>
          {latest && (
            <section className="repository-hero">
              <Terrain />
              <small>Recently updated</small>
              <h2>
                {latest.owner} / <strong>{latest.name}</strong>
              </h2>
              <p>
                <GitBranch size={15} />
                {latest.default_branch} · {latest.total_files.toLocaleString()} files ·{' '}
                {latest.status.replace(/_/g, ' ')}
              </p>
              <Link className="action" to={repoPath(latest.id)}>
                Open repository
                <ArrowUpRight />
              </Link>
            </section>
          )}
          <div className="catalog-heading">
            <h2>
              Repositories <span>{repos.length}</span>
            </h2>
            <label>
              <Search size={16} />
              <input
                aria-label="Filter repositories"
                placeholder="Filter by owner or name"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
            </label>
            <button
              aria-label="Refresh repositories"
              disabled={query.isFetching}
              onClick={() => query.refetch()}
            >
              <RefreshCw size={18} />
            </button>
          </div>
          {!repos.length ? (
            <State title="Your workspace starts with a repository">
              <p>
                Connect a GitHub repository to explore its code, dependencies and conversations.
              </p>
              <Link to="/repositories/new" className="action">
                Connect your first repository
                <ArrowRight />
              </Link>
            </State>
          ) : !found.length ? (
            <State title="No matching repositories">
              <button onClick={() => setFilter('')}>Clear filter</button>
            </State>
          ) : (
            <div className="repository-list">
              {found.map((r) => (
                <Link className="repository-row" key={r.id} to={repoPath(r.id)}>
                  <span className="repo-icon">
                    <FolderGit2 />
                  </span>
                  <span>
                    <strong>{r.name}</strong>
                    <small>
                      {r.owner}
                      {r.is_private && ' · Private'}
                    </small>
                  </span>
                  <span>{r.language || 'Unspecified'}</span>
                  <span className="repo-state">{r.status.replace(/_/g, ' ')}</span>
                  <time>{date(r.updated_at)}</time>
                  <ArrowUpRight size={16} />
                </Link>
              ))}
            </div>
          )}
        </>
      )}
      <Creator />
    </div>
  )
}
export function Connect({ session }: { session: Identity }) {
  const [url, setUrl] = useState(''),
    [token, setToken] = useState(''),
    [pending, setPending] = useState(false),
    [error, setError] = useState('')
  const lock = useRef(false),
    life = useLifetime(),
    client = useQueryClient(),
    navigate = useNavigate()
  async function submit(e: React.FormEvent) {
    e.preventDefault()
    if (lock.current) return
    lock.current = true
    setPending(true)
    setError('')
    const body = JSON.stringify({ url: url.trim(), token: token.trim() || null })
    setToken('')
    try {
      const repo = await request<Repository>(session, 'repositories/connect', life.current.signal, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body,
      })
      if (!current(session) || life.current.signal.aborted) return
      client.invalidateQueries({ queryKey: ['repositories'] })
      navigate(repoPath(repo.id), { replace: true })
    } catch (e) {
      if (!life.current.signal.aborted && current(session))
        setError(e instanceof Error ? e.message : 'Connection failed')
    } finally {
      lock.current = false
      if (!life.current.signal.aborted) setPending(false)
    }
  }
  return (
    <div className="repository-page connect-page">
      <Link to="/dashboard">← Workspace</Link>
      <div className="eyebrow">Bring your code into focus</div>
      <h1>Connect a repository</h1>
      <p>
        Use the GitHub URL of a public repository, or supply a personal access token for a private
        repository you can access.
      </p>
      <form onSubmit={submit}>
        <label htmlFor="connect-url">GitHub repository URL</label>
        <input
          required
          id="connect-url"
          type="url"
          value={url}
          disabled={pending}
          placeholder="https://github.com/owner/repository"
          onChange={(e) => setUrl(e.target.value)}
        />
        <label htmlFor="connect-token">
          <Lock size={15} />
          Personal access token <small>Optional</small>
        </label>
        <input
          id="connect-token"
          type="password"
          autoComplete="off"
          value={token}
          disabled={pending}
          onChange={(e) => setToken(e.target.value)}
        />
        <p className="form-help">
          The token is sent only with this request and cleared from the form on submission.
        </p>
        {error && <p role="alert">{error}</p>}
        <button className="action" disabled={pending}>
          {pending ? 'Connecting…' : 'Connect repository'}
          <ArrowRight size={18} />
        </button>
      </form>
    </div>
  )
}
export function Overview({ session }: { session: Identity }) {
  const { repoId = '' } = useParams(),
    path = 'repositories/' + encodeURIComponent(repoId)
  const client = useQueryClient(),
    life = useLifetime(),
    navigate = useNavigate(),
    lock = useRef(false)
  const [pending, setPending] = useState(''),
    [notice, setNotice] = useState(''),
    [error, setError] = useState(''),
    [confirm, setConfirm] = useState(false)
  const query = useQuery({
    queryKey: ['repositories', repoId],
    queryFn: ({ signal }) => request<Repository>(session, path, signal),
    refetchInterval: (q) => (!q.state.error && q.state.data && busy(q.state.data) ? 2500 : false),
  })
  const repo = query.data
  const reduced = useReducedMotion() || document.documentElement.dataset.motion === 'reduce'
  async function action(kind: string, method = 'POST') {
    if (lock.current) return
    lock.current = true
    setPending(kind)
    setError('')
    setNotice('')
    try {
      await request(
        session,
        path + (kind === 'disconnect' ? '' : '/' + kind),
        life.current.signal,
        { method },
      )
      if (!current(session) || life.current.signal.aborted) return
      if (kind === 'disconnect') {
        client.removeQueries({ queryKey: ['repositories', repoId] })
        client.invalidateQueries({ queryKey: ['repositories'] })
        navigate('/dashboard', { replace: true })
        return
      }
      await client.invalidateQueries({ queryKey: ['repositories'] })
      if (current(session) && !life.current.signal.aborted)
        setNotice(kind === 'analyze' ? 'Analysis complete.' : 'Embedding synchronization complete.')
    } catch (e) {
      if (!life.current.signal.aborted && current(session))
        setError(e instanceof Error ? e.message : 'Request failed')
    } finally {
      lock.current = false
      if (!life.current.signal.aborted) {
        setPending('')
        setConfirm(false)
      }
    }
  }
  if (query.isPending)
    return (
      <div className="repository-page">
        <State title="Loading repository…" />
      </div>
    )
  if (query.isError || !repo)
    return (
      <div className="repository-page">
        <State title="Repository unavailable">
          <p>{query.error?.message}</p>
          <button onClick={() => query.refetch()}>Retry</button>
          <Link to="/dashboard">Return to workspace</Link>
        </State>
      </div>
    )
  const tools = [
    [Braces, 'Code exploration', 'code'],
    [MessageSquareText, 'Codebase chat', 'chat'],
    [Bot, 'Agent workflows', 'agents'],
    [Braces, 'Documentation Generator', 'docs'],
    [Bot, 'Security Dashboard', 'security'],
    [GitCompare, 'Compare repositories', 'compare'],
    [Network, 'Architecture visualization', 'visualization'],
    [Network, 'Dependency Explorer', 'dependencies'],
  ] as const
  const unavailable = repo.status !== 'ready' || !!repo.deletion_requested_at
  return (
    <div className="repository-page">
      <Link to="/dashboard">← Workspace</Link>
      <div className="page-heading">
        <div>
          <small className="eyebrow">
            {repo.is_private ? 'Private repository' : 'Public repository'}
          </small>
          <h1>{repo.full_name}</h1>
        </div>
        <button aria-label="Refresh repository" onClick={() => query.refetch()}>
          <RefreshCw />
        </button>
      </div>
      <section className="repository-hero">
        <Terrain />
        <p>{repo.description || 'No repository description provided.'}</p>
        <p>
          <GitBranch size={16} />
          {repo.default_branch}
        </p>
        <span className="repo-state">{repo.status.replace(/_/g, ' ')}</span>
      </section>
      <dl className="repo-metrics">
        {Object.entries({
          Files: repo.total_files,
          'Processed files': repo.processed_files,
          Stars: repo.stars_count,
          Forks: repo.forks_count,
          'Open issues': repo.open_issues_count,
          'Size (KB)': repo.size_kb,
        }).map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v.toLocaleString()}</dd>
          </div>
        ))}
      </dl>
      <section className="repo-index">
        <div>
          <h2>Indexing &amp; intelligence</h2>
          <p>Ingestion · {repo.status.replace(/_/g, ' ')}</p>
          <p>
            Embeddings · {repo.embedding_status.replace(/_/g, ' ')} · {repo.embedded_units_count}{' '}
            units
          </p>
          {busy(repo) && (
            <progress
              aria-label="Files processed"
              max={repo.total_files || 1}
              value={repo.processed_files}
            />
          )}
        </div>
        <div className="repo-controls">
          <button
            className="quiet"
            disabled={!!pending || unavailable || busy(repo)}
            onClick={() => action('analyze')}
          >
            {pending === 'analyze' ? 'Analyzing…' : 'Analyze code'}
          </button>
          <button
            className="action"
            disabled={!!pending || unavailable || busy(repo)}
            onClick={() => action('embeddings')}
          >
            {pending === 'embeddings' ? 'Syncing…' : 'Sync embeddings'}
          </button>
        </div>
      </section>
      {notice && <p role="status">{notice}</p>}
      {error && <p role="alert">{error}</p>}
      <h2>Explore this repository</h2>
      <div className="repository-tools">
        {tools.map(([Icon, label, tool]) => (
          <motion.div key={tool} whileHover={reduced ? undefined : { y: -3 }}>
            <Link
              to={
                tool === 'code'
                  ? repoPath(repo.id) + '/code'
                  : tool === 'chat'
                    ? repoPath(repo.id) + '/chat'
                    : ['agents', 'docs', 'security', 'visualization', 'dependencies'].includes(tool)
                      ? repoPath(repo.id) + '/' + tool
                      : tool === 'compare'
                        ? '/compare'
                      : '/workspace'
              }
              state={{ repoId: repo.id, tool }}
            >
              <Icon />
              <span>{label}</span>
              <ArrowUpRight size={16} />
            </Link>
          </motion.div>
        ))}
      </div>
      <dl className="repo-details">
        <div>
          <dt>Language</dt>
          <dd>{repo.language || 'Unspecified'}</dd>
        </div>
        <div>
          <dt>Connected</dt>
          <dd>{date(repo.created_at)}</dd>
        </div>
        <div>
          <dt>Last updated</dt>
          <dd>{date(repo.updated_at)}</dd>
        </div>
        {repo.last_commit_sha && (
          <div>
            <dt>Commit</dt>
            <dd>{repo.last_commit_sha.slice(0, 12)}</dd>
          </div>
        )}
      </dl>
      <section className="disconnect">
        <h2>Disconnect repository</h2>
        <p>
          Removes this repository and its index from your workspace. The GitHub repository is
          unaffected.
        </p>
        {confirm ? (
          <div role="group" aria-label="Confirm disconnect">
            <button className="quiet" disabled={!!pending} onClick={() => setConfirm(false)}>
              Keep repository
            </button>
            <button
              className="quiet"
              disabled={!!pending}
              onClick={() => action('disconnect', 'DELETE')}
            >
              {pending ? 'Disconnecting…' : 'Confirm disconnect'}
            </button>
          </div>
        ) : (
          <button className="quiet" onClick={() => setConfirm(true)}>
            Disconnect
          </button>
        )}
      </section>
    </div>
  )
}

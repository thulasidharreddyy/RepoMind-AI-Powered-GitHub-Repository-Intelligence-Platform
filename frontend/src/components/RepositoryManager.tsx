import React, { useState, useEffect, useCallback } from 'react'
import {
  FolderGit2,
  RefreshCw,
  Trash2,
  FileText,
  CheckCircle2,
  AlertCircle,
  Clock,
  ExternalLink,
  Code2,
  GitFork,
  Lock,
} from 'lucide-react'
import Button from '@/components/ui/Button'
import { current, type Identity } from '@/utils/useSession'
import { authFetch } from '@/utils/authFetch'

interface Repository {
  id: string
  owner: string
  name: string
  full_name: string
  url: string
  description?: string
  default_branch: string
  is_private: boolean
  language?: string
  stars_count: number
  forks_count: number
  has_token: boolean
  masked_token?: string
  status: string
  status_message?: string
  last_commit_sha?: string
  last_commit_message?: string
  total_files: number
  processed_files: number
  created_at: string
}

interface RepositoryFile {
  id: string
  path: string
  size_bytes: number
  extension?: string
  is_binary: boolean
  is_ignored: boolean
}

interface FileContent {
  id: string
  path: string
  size_bytes: number
  is_binary: boolean
  content?: string
}

interface RepositoryManagerProps {
  session: Identity
  focusRepoId?: string | null
  focusRequestNonce?: number
  onInspectGraph?: (repoId: string) => void
}

export const RepositoryManager: React.FC<RepositoryManagerProps> = ({
  session,
  focusRepoId = null,
  focusRequestNonce = 0,
  onInspectGraph,
}) => {
  const [repos, setRepos] = useState<Repository[]>([])
  const [connecting, setConnecting] = useState(false)
  const [repoUrl, setRepoUrl] = useState('')
  const [token, setToken] = useState('')
  const [showTokenInput, setShowTokenInput] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [successMsg, setSuccessMsg] = useState<string | null>(null)

  // Selected repo for file tree inspection
  const [selectedRepo, setSelectedRepo] = useState<Repository | null>(null)
  const [treeFiles, setTreeFiles] = useState<RepositoryFile[]>([])
  const [treeLoading, setTreeLoading] = useState(false)

  // Selected file for content preview
  const [activeFile, setActiveFile] = useState<FileContent | null>(null)
  const [fileLoading, setFileLoading] = useState(false)

  // Polling and post-mutation refreshes belong to this mount and session.
  const lifetime = React.useRef<AbortController | null>(null)
  React.useLayoutEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    return () => controller.abort()
  }, [])

  // Fetch repositories list
  const fetchRepositories = useCallback(async () => {
    try {
      const signal = lifetime.current?.signal
      if (!signal || signal.aborted || !current(session)) return
      const resp = await authFetch('/api/v1/repositories', { signal })
      if (resp.ok && !signal.aborted && current(session)) {
        const data = await resp.json()
        if (!signal.aborted && current(session)) setRepos(data)
      }
    } catch {
      if (!lifetime.current?.signal.aborted && current(session)) setError('Failed to fetch repositories')
    }
  }, [session])

  useEffect(() => {
    fetchRepositories()
  }, [fetchRepositories])

  // Polling for repositories currently in progress
  useEffect(() => {
    const hasPending = repos.some(
      (r) =>
        r.status === 'connected' ||
        r.status === 'fetching_tree' ||
        r.status === 'fetching_files' ||
        r.status === 'parsing'
    )
    if (!hasPending) return

    const timer = setInterval(() => {
      fetchRepositories()
    }, 2500)
    return () => clearInterval(timer)
  }, [repos, fetchRepositories])

  // Handle repository connection
  const handleConnect = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!repoUrl.trim()) return

    setConnecting(true)
    setError(null)
    setSuccessMsg(null)

    try {
      const resp = await authFetch('/api/v1/repositories/connect', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          url: repoUrl.trim(),
          token: token.trim() ? token.trim() : null,
        }),
      })

      const data = await resp.json()

      if (!resp.ok) {
        throw new Error(data.detail || 'Failed to connect repository')
      }

      setSuccessMsg(`Repository '${data.full_name}' connected! Ingestion started.`)
      setRepoUrl('')
      setToken('')
      setShowTokenInput(false)
      await fetchRepositories()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Connection failed')
    } finally {
      setConnecting(false)
    }
  }

  // Handle disconnect
  const handleDisconnect = async (id: string, name: string) => {
    if (!confirm(`Are you sure you want to disconnect '${name}'?`)) return

    try {
      const resp = await authFetch(`/api/v1/repositories/${id}`, { method: 'DELETE' })
      if (resp.ok) {
        if (selectedRepo?.id === id) {
          setSelectedRepo(null)
          setTreeFiles([])
          setActiveFile(null)
        }
        await fetchRepositories()
      }
    } catch (err) {
      console.error('Failed to disconnect repository', err)
    }
  }

  // Load repository tree
  const handleViewTree = useCallback(async (repo: Repository) => {
    setSelectedRepo(repo)
    setActiveFile(null)
    setTreeLoading(true)

    try {
      const resp = await authFetch(`/api/v1/repositories/${repo.id}/tree`)
      if (resp.ok) {
        const data = await resp.json()
        setTreeFiles(data.files || [])
      }
    } catch (err) {
      console.error('Failed to fetch tree', err)
    } finally {
      setTreeLoading(false)
    }
  }, [])

  useEffect(() => {
    if (!focusRepoId || focusRequestNonce <= 0) return
    const target = repos.find((r) => r.id === focusRepoId)
    if (target) {
      handleViewTree(target)
    }
  }, [focusRepoId, focusRequestNonce, repos, handleViewTree])

  // Load file content (encode each path segment so #, ?, %, spaces, brackets work safely)
  const handleViewFile = async (filePath: string) => {
    if (!selectedRepo) return
    setFileLoading(true)

    try {
      const encodedPath = filePath
        .split('/')
        .map((segment) => encodeURIComponent(segment))
        .join('/')
      const resp = await authFetch(`/api/v1/repositories/${selectedRepo.id}/files/${encodedPath}`)
      if (resp.ok) {
        const data = await resp.json()
        setActiveFile(data)
      } else {
        setError(`Failed to load file '${filePath}' (HTTP ${resp.status}).`)
      }
    } catch (err) {
      console.error('Failed to load file content', err)
    } finally {
      setFileLoading(false)
    }
  }

  const getStatusIcon = (status: string) => {
    switch (status) {
      case 'ready':
        return <CheckCircle2 className="w-4 h-4 text-green-500" />
      case 'error':
        return <AlertCircle className="w-4 h-4 text-red-500" />
      default:
        return <Clock className="w-4 h-4 text-yellow-500 animate-spin" />
    }
  }

  return (
    <div id="repository-manager-panel" className="space-y-8">
      {/* Connect Form Card */}
      <div className="rounded-xl border border-surface-200 dark:border-surface-800 bg-white dark:bg-surface-900 p-6 shadow-sm">
        <div className="flex items-center gap-3 mb-4">
          <FolderGit2 className="w-5 h-5 text-brand-600" />
          <h2 className="text-lg font-semibold text-surface-900 dark:text-surface-50">
            Connect GitHub Repository
          </h2>
        </div>
        <p className="text-sm text-surface-500 mb-6">
          Connect any public repository, or authorized private repository with a Personal Access Token.
        </p>

        <form onSubmit={handleConnect} className="space-y-4">
          <div>
            <label htmlFor="repository-url" className="block text-xs font-medium text-surface-700 dark:text-surface-300 mb-1">
              Repository URL (HTTPS)
            </label>
            <div className="flex gap-3">
              <input
                type="text"
                id="repository-url"
                placeholder="https://github.com/tiangolo/fastapi"
                value={repoUrl}
                onChange={(e) => setRepoUrl(e.target.value)}
                required
                className="flex-1 rounded-lg border border-surface-300 dark:border-surface-700 bg-surface-50 dark:bg-surface-950 px-3.5 py-2 text-sm text-surface-900 dark:text-surface-100 placeholder-surface-400 focus:outline-none focus:ring-2 focus:ring-brand-500"
              />
              <Button type="submit" disabled={connecting || !repoUrl.trim()}>
                {connecting ? 'Validating...' : 'Connect'}
              </Button>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setShowTokenInput(!showTokenInput)}
              className="text-xs text-brand-600 hover:text-brand-700 dark:text-brand-400 flex items-center gap-1 font-medium"
            >
              <Lock className="w-3.5 h-3.5" />
              {showTokenInput ? 'Hide private token options' : 'Connect private repository (add PAT token)'}
            </button>
          </div>

          {showTokenInput && (
            <div className="p-4 rounded-lg bg-surface-50 dark:bg-surface-950 border border-surface-200 dark:border-surface-800 space-y-2">
              <label className="block text-xs font-medium text-surface-700 dark:text-surface-300">
                GitHub Personal Access Token (PAT)
              </label>
              <input
                type="password"
                placeholder="ghp_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                className="w-full rounded-lg border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-900 px-3 py-1.5 text-xs text-surface-900 dark:text-surface-100 placeholder-surface-400 focus:outline-none focus:ring-2 focus:ring-brand-500"
              />
              <p className="text-[11px] text-surface-400">
                Encrypted at rest using Fernet symmetric encryption. Never displayed or exposed to the browser.
              </p>
            </div>
          )}

          {error && (
            <div className="p-3 rounded-lg bg-red-50 dark:bg-red-950/40 border border-red-200 dark:border-red-800 text-xs text-red-700 dark:text-red-300 flex items-start gap-2">
              <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
              <div>{error}</div>
            </div>
          )}

          {successMsg && (
            <div className="p-3 rounded-lg bg-green-50 dark:bg-green-950/40 border border-green-200 dark:border-green-800 text-xs text-green-700 dark:text-green-300 flex items-center gap-2">
              <CheckCircle2 className="w-4 h-4 shrink-0" />
              <div>{successMsg}</div>
            </div>
          )}
        </form>
      </div>

      {/* Connected Repositories List */}
      <div className="rounded-xl border border-surface-200 dark:border-surface-800 bg-white dark:bg-surface-900 p-6 shadow-sm">
        <div className="flex items-center justify-between mb-4">
          <div className="flex items-center gap-2">
            <h3 className="text-md font-semibold text-surface-900 dark:text-surface-50">
              Connected Repositories
            </h3>
            <span className="text-xs font-mono px-2 py-0.5 rounded bg-surface-100 dark:bg-surface-800 text-surface-600 dark:text-surface-300">
              {repos.length}
            </span>
          </div>
          <Button variant="outline" onClick={fetchRepositories} className="text-xs py-1 px-2.5">
            <RefreshCw className="w-3.5 h-3.5 mr-1" />
            Refresh
          </Button>
        </div>

        {repos.length === 0 ? (
          <div className="text-center py-8 text-surface-400 text-sm">
            No repositories connected yet. Use the form above to add your first codebase.
          </div>
        ) : (
          <div className="divide-y divide-surface-200 dark:divide-surface-800">
            {repos.map((repo) => (
              <div key={repo.id} className="py-4 first:pt-0 last:pb-0 flex flex-col gap-2">
                <div className="flex items-start justify-between">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-medium text-surface-900 dark:text-surface-50 text-sm">
                        {repo.full_name}
                      </span>
                      {repo.is_private && (
                        <span className="text-[10px] bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-200 px-1.5 py-0.5 rounded font-mono">
                          Private
                        </span>
                      )}
                      <a
                        href={repo.url}
                        target="_blank"
                        rel="noreferrer"
                        className="text-surface-400 hover:text-surface-600"
                      >
                        <ExternalLink className="w-3.5 h-3.5" />
                      </a>
                    </div>
                    {repo.description && (
                      <p className="text-xs text-surface-500 mt-1 line-clamp-1">{repo.description}</p>
                    )}
                  </div>

                  <div className="flex items-center gap-2">
                    {onInspectGraph && (
                      <Button
                        variant="outline"
                        onClick={() => onInspectGraph(repo.id)}
                        className="text-xs py-1 px-2.5"
                      >
                        <GitFork className="w-3.5 h-3.5 mr-1" />
                        Inspect Graph
                      </Button>
                    )}
                    <Button
                      variant={selectedRepo?.id === repo.id ? 'primary' : 'outline'}
                      onClick={() => handleViewTree(repo)}
                      className="text-xs py-1 px-2.5"
                    >
                      <Code2 className="w-3.5 h-3.5 mr-1" />
                      Explore Tree
                    </Button>
                    <button
                      onClick={() => handleDisconnect(repo.id, repo.full_name)}
                      className="p-1.5 text-surface-400 hover:text-red-600 rounded hover:bg-surface-100 dark:hover:bg-surface-800 transition-colors"
                      title="Disconnect repository"
                    >
                      <Trash2 className="w-4 h-4" />
                    </button>
                  </div>
                </div>

                {/* Status and metadata footer */}
                <div className="flex items-center gap-4 text-xs text-surface-500">
                  <div className="flex items-center gap-1.5 font-mono">
                    {getStatusIcon(repo.status)}
                    <span className="capitalize">{repo.status}</span>
                  </div>
                  <span>Branch: <span className="font-mono text-surface-700 dark:text-surface-300">{repo.default_branch}</span></span>
                  <span>Files: <span className="font-mono text-surface-700 dark:text-surface-300">{repo.total_files}</span></span>
                  {repo.masked_token && (
                    <span className="text-[11px] text-surface-400 font-mono">Token: {repo.masked_token}</span>
                  )}
                </div>

                {repo.status_message && (
                  <p className="text-[11px] text-surface-400 italic">{repo.status_message}</p>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* File Tree Explorer (if a repository is selected) */}
      {selectedRepo && (
        <div className="rounded-xl border border-surface-200 dark:border-surface-800 bg-white dark:bg-surface-900 p-6 shadow-sm space-y-4">
          <div className="flex items-center justify-between border-b border-surface-200 dark:border-surface-800 pb-3">
            <div>
              <h3 className="text-md font-semibold text-surface-900 dark:text-surface-50">
                File Tree: {selectedRepo.full_name}
              </h3>
              <p className="text-xs text-surface-400 font-mono">
                {treeFiles.length} files detected (Branch: {selectedRepo.default_branch})
              </p>
            </div>
            <button
              onClick={() => setSelectedRepo(null)}
              className="text-xs text-surface-400 hover:text-surface-600"
            >
              Close
            </button>
          </div>

          {treeLoading ? (
            <div className="py-8 text-center text-xs text-surface-400 animate-pulse">
              Loading repository file tree...
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {/* File List */}
              <div className="max-h-96 overflow-y-auto rounded-lg border border-surface-200 dark:border-surface-800 divide-y divide-surface-100 dark:divide-surface-800/60 font-mono text-xs">
                {treeFiles.map((f) => (
                  <button
                    key={f.id}
                    onClick={() => handleViewFile(f.path)}
                    className={`w-full text-left px-3 py-2 flex items-center justify-between hover:bg-surface-100 dark:hover:bg-surface-800 transition-colors ${
                      activeFile?.path === f.path ? 'bg-brand-50 dark:bg-brand-950/40 text-brand-700 dark:text-brand-300' : ''
                    }`}
                  >
                    <div className="flex items-center gap-2 truncate">
                      <FileText className="w-3.5 h-3.5 shrink-0 text-surface-400" />
                      <span className="truncate">{f.path}</span>
                    </div>
                    <span className="text-[10px] text-surface-400 shrink-0 ml-2">
                      {(f.size_bytes / 1024).toFixed(1)} KB
                    </span>
                  </button>
                ))}
              </div>

              {/* File Content Preview */}
              <div className="rounded-lg border border-surface-200 dark:border-surface-800 bg-surface-50 dark:bg-surface-950 p-4 max-h-96 overflow-y-auto">
                {fileLoading ? (
                  <div className="text-xs text-surface-400 animate-pulse">Loading content...</div>
                ) : activeFile ? (
                  <div className="space-y-2">
                    <div className="flex items-center justify-between border-b border-surface-200 dark:border-surface-800 pb-2">
                      <span className="font-mono text-xs font-medium text-surface-800 dark:text-surface-200 truncate">
                        {activeFile.path}
                      </span>
                      <span className="text-[10px] text-surface-400 font-mono">
                        {activeFile.size_bytes} bytes
                      </span>
                    </div>
                    {activeFile.is_binary ? (
                      <div className="text-xs text-surface-400 italic py-4 text-center">
                        Binary file — preview not available.
                      </div>
                    ) : (
                      <pre className="font-mono text-xs text-surface-800 dark:text-surface-200 whitespace-pre-wrap overflow-x-auto">
                        {activeFile.content || '(Empty file)'}
                      </pre>
                    )}
                  </div>
                ) : (
                  <div className="text-xs text-surface-400 italic text-center py-16">
                    Select a file from the tree to preview its content.
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export default RepositoryManager

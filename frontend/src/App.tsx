/*
  RepoMind – Root App Component (Phase 1 skeleton)
  =================================================
  This is the application shell. In Phase 10 it will contain:
  - React Router with all 15 pages
  - Theme context (light/dark)
  - React Query provider
  - Auth context

  For now it renders a minimal health-check page so we can verify
  the full stack: frontend → backend → health endpoint.
*/

import { useState, useEffect, useCallback } from 'react'
import Button from '@/components/ui/Button'
import RepositoryManager from '@/components/RepositoryManager'
import RagChatPanel from '@/components/RagChatPanel'
import AgentWorkflowPanel from '@/components/AgentWorkflowPanel'

interface HealthData {
  status: string
  version: string
  environment: string
  database: { status: string; detail?: string }
  ollama: { status: string; detail?: string }
  configuration: {
    llm_model: string
    embedding_model: string
    max_file_size_kb: number
    max_repo_files: number
    rag_top_k: number
  }
}

function StatusBadge({ status }: { status: string }) {
  const colors: Record<string, string> = {
    ok: 'bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200',
    degraded: 'bg-yellow-100 text-yellow-800 dark:bg-yellow-900 dark:text-yellow-200',
    connected: 'bg-green-100 text-green-800 dark:bg-green-900 dark:text-green-200',
    disconnected: 'bg-red-100 text-red-800 dark:bg-red-900 dark:text-red-200',
    unknown: 'bg-surface-100 text-surface-600',
  }
  return (
    <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium ${colors[status] ?? colors.unknown}`}>
      {status}
    </span>
  )
}

function App() {
  const [health, setHealth] = useState<HealthData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const fetchHealth = useCallback(() => {
    setLoading(true)
    setError(null)
    fetch('/api/v1/health')
      .then((r) => r.json())
      .then((data) => {
        setHealth(data)
        setLoading(false)
      })
      .catch((err) => {
        setError(String(err))
        setLoading(false)
      })
  }, [])

  useEffect(() => {
    fetchHealth()
  }, [fetchHealth])

  return (
    <div className="min-h-screen bg-surface-50 dark:bg-surface-950 font-sans">
      {/* Header */}
      <header className="border-b border-surface-200 dark:border-surface-800 bg-white dark:bg-surface-900">
        <div className="max-w-4xl mx-auto px-6 py-4 flex items-center gap-3">
          <div className="w-8 h-8 rounded-lg bg-brand-600 flex items-center justify-center">
            <span className="text-white font-bold text-sm">R</span>
          </div>
          <h1 className="text-lg font-semibold text-surface-900 dark:text-surface-50">
            RepoMind
          </h1>
          <span className="text-xs text-surface-400">Phase 1 — System Health</span>
          <div className="ml-auto">
            <Button
              variant="outline"
              onClick={fetchHealth}
              disabled={loading}
              className="text-xs py-1 px-3"
            >
              {loading ? 'Checking...' : 'Refresh Status'}
            </Button>
          </div>
        </div>
      </header>

      {/* Main */}
      <main className="max-w-4xl mx-auto px-6 py-10">
        <h2 className="text-2xl font-bold text-surface-900 dark:text-surface-50 mb-2">
          System Status
        </h2>
        <p className="text-surface-500 mb-8 text-sm">
          Live health check — verifies frontend → backend → database connectivity.
        </p>

        {loading && (
          <div className="text-surface-500 animate-pulse">Connecting to backend...</div>
        )}

        {error && (
          <div className="rounded-lg border border-red-200 bg-red-50 p-4 text-red-700 text-sm">
            <strong>Backend unreachable.</strong> {error}
            <p className="mt-1 text-xs">Make sure uvicorn is running: <code className="font-mono bg-red-100 px-1 rounded">uvicorn app.main:app --reload</code></p>
          </div>
        )}

        {health && (
          <div className="space-y-4">
            {/* Overall */}
            <div className="rounded-xl border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900 p-5">
              <div className="flex items-center justify-between mb-3">
                <span className="font-medium text-surface-900 dark:text-surface-50">Overall</span>
                <StatusBadge status={health.status} />
              </div>
              <div className="grid grid-cols-2 gap-2 text-sm text-surface-500">
                <span>Version: <span className="text-surface-700 dark:text-surface-300 font-mono">{health.version}</span></span>
                <span>Environment: <span className="text-surface-700 dark:text-surface-300">{health.environment}</span></span>
              </div>
            </div>

            {/* Database */}
            <div className="rounded-xl border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900 p-5">
              <div className="flex items-center justify-between mb-2">
                <span className="font-medium text-surface-900 dark:text-surface-50">PostgreSQL</span>
                <StatusBadge status={health.database.status} />
              </div>
              <p className="text-xs text-surface-400 font-mono">{health.database.detail ?? '—'}</p>
            </div>

            {/* Ollama */}
            <div className="rounded-xl border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900 p-5">
              <div className="flex items-center justify-between mb-2">
                <span className="font-medium text-surface-900 dark:text-surface-50">Ollama LLM</span>
                <StatusBadge status={health.ollama.status} />
              </div>
              <p className="text-xs text-surface-400 font-mono">{health.ollama.detail ?? '—'}</p>
            </div>

            {/* Config */}
            <div className="rounded-xl border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900 p-5">
              <span className="font-medium text-surface-900 dark:text-surface-50 block mb-3">Configuration</span>
              <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
                {Object.entries(health.configuration).map(([k, v]) => (
                  <div key={k} className="flex justify-between">
                    <dt className="text-surface-400">{k.replace(/_/g,' ')}</dt>
                    <dd className="text-surface-700 dark:text-surface-300 font-mono text-xs">{String(v)}</dd>
                  </div>
                ))}
              </dl>
            </div>
          </div>
        )}

        {/* Phase 2: GitHub Repository Intelligence & Management */}
        <div className="mt-10">
          <RepositoryManager />
        </div>

        {/* Phase 5: Natural-Language Codebase RAG Q&A */}
        <div className="mt-8">
          <RagChatPanel />
        </div>

        {/* Phase 6: Multi-Agent LangGraph Orchestration */}
        <div className="mt-8">
          <AgentWorkflowPanel />
        </div>
      </main>
    </div>
  )
}

export default App

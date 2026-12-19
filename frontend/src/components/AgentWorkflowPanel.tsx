import React, { useCallback, useEffect, useRef, useState } from 'react'
import {
  Bot,
  Send,
  History,
  Trash2,
  CheckCircle2,
  ShieldAlert,
  AlertCircle,
  GitBranch,
  FileCode2,
  RotateCcw,
} from 'lucide-react'
import Button from '@/components/ui/Button'
import { motion, useReducedMotion } from 'motion/react'
import { DocumentView } from '../agents/DocumentView'
import '../agents/agents.css'
import { authFetch } from '@/utils/authFetch'

interface RepositorySummary {
  id: string
  full_name: string
  status: string
  embedding_status: string
  embedded_units_count: number
}

interface AgentStep {
  id?: string | null
  step_index: number
  node_name: string
  agent_name?: string | null
  tool_name?: string | null
  tool_args_json?: Record<string, unknown> | null
  summary?: string | null
  latency_ms: number
  status: string
}

interface AgentSourceReference {
  id?: string | null
  code_unit_id?: string | null
  rank: number
  file_path: string
  language?: string | null
  unit_type?: string | null
  symbol_name?: string | null
  start_line: number
  end_line: number
  similarity_score: number
  snippet?: string | null
  cited_in_answer: boolean
  included_in_prompt?: boolean | null
  agent_name?: string | null
  source_tool?: string | null
}

interface AgentStructuredFinding {
  agent_name: string
  category: string
  summary: string
  cited_sources: string[]
  rejected_citations: string[]
  evidence_verified: boolean
  uncertainty_note?: string | null
}

interface AgentRunSummary {
  id: string
  repository_id: string
  repository_full_name?: string | null
  query: string
  requested_agent?: string | null
  routed_agent: string
  used_rag_bypass: boolean
  evidence_available?: boolean
  grounded: boolean
  grounding_status?: string
  abstained: boolean
  status: string
  steps_executed: number
  tool_calls_count: number
  model_name?: string | null
  total_latency_ms?: number | null
  created_at: string
}

interface AgentRunDetail extends AgentRunSummary {
  routing_reason?: string | null
  final_answer?: string | null
  error_message?: string | null
  rejected_citations?: string[]
  findings?: AgentStructuredFinding[]
  steps: AgentStep[]
  sources: AgentSourceReference[]
}

const AGENT_MODES: Array<{ value: string; label: string }> = [
  { value: 'auto', label: 'Auto-Route (LangGraph Router)' },
  { value: 'repo_analysis', label: 'Repository Analysis Agent' },
  { value: 'architecture', label: 'Architecture Agent' },
  { value: 'documentation', label: 'Documentation Agent' },
  { value: 'bug_analysis', label: 'Bug Analysis Agent' },
  { value: 'security', label: 'Security Review Agent' },
  { value: 'general_rag', label: 'Direct RAG Bypass (Phase 5)' },
]

const isAbortError = (err: unknown): boolean =>
  typeof err === 'object' && err !== null && (err as { name?: string }).name === 'AbortError'

export const AgentWorkflowPanel: React.FC<{
  initialRepoId?: string | null
  lockRepository?: boolean
  initialMode?: string
  onSource?: (repoId: string, source: AgentSourceReference) => void
}> = ({ initialRepoId = null, lockRepository = false, initialMode = 'auto', onSource }) => {
  const reduced = useReducedMotion() || document.documentElement.dataset.motion === 'reduce'
  const [executionStatus, setExecutionStatus] = useState('idle')
  const [copyNotice, setCopyNotice] = useState('')
  const preferredRepoRef = useRef(initialRepoId)
  const [repos, setRepos] = useState<RepositorySummary[]>([])
  const [selectedRepoId, setSelectedRepoId] = useState<string>('')
  const [requestedAgent, setRequestedAgent] = useState<string>(initialMode)
  const [query, setQuery] = useState('')
  const [streaming, setStreaming] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [activeRunId, setActiveRunId] = useState<string | null>(null)
  const [routedAgent, setRoutedAgent] = useState<string | null>(null)
  const [routingReason, setRoutingReason] = useState<string | null>(null)
  const [usedRagBypass, setUsedRagBypass] = useState<boolean>(false)
  const [evidenceAvailable, setEvidenceAvailable] = useState<boolean>(false)
  const [grounded, setGrounded] = useState<boolean>(false)
  const [groundingStatus, setGroundingStatus] = useState<string>('ungrounded')
  const [abstained, setAbstained] = useState<boolean>(false)
  const [logicalSteps, setLogicalSteps] = useState<number>(0)
  const [answer, setAnswer] = useState<string>('')
  const [findings, setFindings] = useState<AgentStructuredFinding[]>([])
  const [steps, setSteps] = useState<AgentStep[]>([])
  const [sources, setSources] = useState<AgentSourceReference[]>([])
  const [rejectedCitations, setRejectedCitations] = useState<string[]>([])
  const [expandedSnippetKey, setExpandedSnippetKey] = useState<string | null>(null)

  const [runs, setRuns] = useState<AgentRunSummary[]>([])
  const [runsLoading, setRunsLoading] = useState(false)
  const [runDetailLoading, setRunDetailLoading] = useState(false)
  const [historyError, setHistoryError] = useState<string | null>(null)

  const activeRepoIdRef = useRef<string>('')
  const reposSeqRef = useRef(0)
  const listSeqRef = useRef(0)
  const detailSeqRef = useRef(0)
  const streamSeqRef = useRef(0)
  const deleteSeqRef = useRef(0)

  const reposAbortRef = useRef<AbortController | null>(null)
  const listAbortRef = useRef<AbortController | null>(null)
  const detailAbortRef = useRef<AbortController | null>(null)
  const streamAbortRef = useRef<AbortController | null>(null)
  const streamReaderRef = useRef<ReadableStreamDefaultReader<Uint8Array> | null>(null)
  const isMountedRef = useRef(true)

  useEffect(() => {
    isMountedRef.current = true
    return () => {
      isMountedRef.current = false
      reposAbortRef.current?.abort()
      listAbortRef.current?.abort()
      detailAbortRef.current?.abort()
      streamAbortRef.current?.abort()
      const rOnUnmount = streamReaderRef.current
      if (rOnUnmount && typeof rOnUnmount.cancel === 'function') {
        void rOnUnmount.cancel().catch(() => {})
      }
    }
  }, [])

  const clearCurrentOutput = useCallback(() => {
    setExecutionStatus('idle')
    setCopyNotice('')
    setActiveRunId(null)
    setRoutedAgent(null)
    setRoutingReason(null)
    setUsedRagBypass(false)
    setEvidenceAvailable(false)
    setGrounded(false)
    setGroundingStatus('ungrounded')
    setAbstained(false)
    setLogicalSteps(0)
    setAnswer('')
    setFindings([])
    setSteps([])
    setSources([])
    setRejectedCitations([])
    setExpandedSnippetKey(null)
  }, [])

  const invalidateViewRequests = useCallback(() => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null
    const rActive = streamReaderRef.current
    if (rActive && typeof rActive.cancel === 'function') {
      void rActive.cancel().catch(() => {})
    }
    streamReaderRef.current = null
    listAbortRef.current?.abort()
    listAbortRef.current = null
    detailAbortRef.current?.abort()
    detailAbortRef.current = null
    listSeqRef.current += 1
    detailSeqRef.current += 1
    streamSeqRef.current += 1
  }, [])

  const loadRuns = useCallback(async (repoId: string) => {
    if (!repoId) {
      setRuns([])
      setHistoryError(null)
      setRunsLoading(false)
      return
    }
    listAbortRef.current?.abort()
    const controller = new AbortController()
    listAbortRef.current = controller
    const seq = ++listSeqRef.current

    setRunsLoading(true)
    setHistoryError(null)

    try {
      const resp = await authFetch(
        `/api/v1/agents/runs?repository_id=${encodeURIComponent(repoId)}`,
        { signal: controller.signal },
      )
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}))
        throw new Error(body.detail || `Failed to load agent history (${resp.status})`)
      }
      const data: AgentRunSummary[] = await resp.json()
      if (
        !isMountedRef.current ||
        listSeqRef.current !== seq ||
        activeRepoIdRef.current !== repoId
      ) {
        return
      }
      setRuns(Array.isArray(data) ? data : [])
    } catch (err) {
      if (isAbortError(err)) return
      if (
        !isMountedRef.current ||
        listSeqRef.current !== seq ||
        activeRepoIdRef.current !== repoId
      ) {
        return
      }
      setHistoryError(err instanceof Error ? err.message : String(err))
      setRuns([])
    } finally {
      if (
        isMountedRef.current &&
        listSeqRef.current === seq &&
        activeRepoIdRef.current === repoId
      ) {
        setRunsLoading(false)
      }
    }
  }, [])

  const fetchRepos = useCallback(async () => {
    reposAbortRef.current?.abort()
    const controller = new AbortController()
    reposAbortRef.current = controller
    const seq = ++reposSeqRef.current

    try {
      const resp = await authFetch('/api/v1/repositories', { signal: controller.signal })
      if (!resp.ok) return
      const data: RepositorySummary[] = await resp.json()
      if (!isMountedRef.current || reposSeqRef.current !== seq) return
      setRepos(data)
      if (lockRepository) {
        const id = data.find((r) => r.id === initialRepoId)?.id ?? ''
        activeRepoIdRef.current = id
        setSelectedRepoId(id)
        return
      }
      if (data.length > 0 && !activeRepoIdRef.current) {
        const preferred =
          data.find((r) => r.id === preferredRepoRef.current) ||
          data.find((r) => r.status === 'ready' && r.embedding_status === 'ready') ||
          data[0]
        activeRepoIdRef.current = preferred.id
        setSelectedRepoId(preferred.id)
      }
    } catch (err) {
      if (!isAbortError(err)) {
        /* ignore background refresh failure */
      }
    }
  }, [initialRepoId, lockRepository])

  useEffect(() => {
    void fetchRepos()
  }, [fetchRepos])

  useEffect(() => {
    activeRepoIdRef.current = selectedRepoId
    invalidateViewRequests()
    setStreaming(false)
    clearCurrentOutput()
    setError(null)
    setRuns([])
    setRunDetailLoading(false)
    if (selectedRepoId) {
      void loadRuns(selectedRepoId)
    }
  }, [selectedRepoId, invalidateViewRequests, clearCurrentOutput, loadRuns])

  const handleSelectRepo = (repoId: string) => {
    if (repoId === selectedRepoId) return
    activeRepoIdRef.current = repoId
    invalidateViewRequests()
    setStreaming(false)
    clearCurrentOutput()
    setError(null)
    setRuns([])
    setSelectedRepoId(repoId)
  }

  const handleResetView = () => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null
    const rActive = streamReaderRef.current
    if (rActive && typeof rActive.cancel === 'function') {
      void rActive.cancel().catch(() => {})
    }
    streamReaderRef.current = null
    detailAbortRef.current?.abort()
    detailAbortRef.current = null
    streamSeqRef.current += 1
    detailSeqRef.current += 1
    setStreaming(false)
    setRunDetailLoading(false)
    clearCurrentOutput()
    setError(null)
  }

  const handleLoadRun = async (runId: string) => {
    const repoAtStart = activeRepoIdRef.current
    if (!repoAtStart) return

    detailAbortRef.current?.abort()
    const controller = new AbortController()
    detailAbortRef.current = controller
    const seq = ++detailSeqRef.current

    setRunDetailLoading(true)
    setHistoryError(null)
    setError(null)

    try {
      const resp = await authFetch(`/api/v1/agents/runs/${encodeURIComponent(runId)}`, {
        signal: controller.signal,
      })
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}))
        throw new Error(body.detail || `Failed to load agent run (${resp.status})`)
      }
      const detail: AgentRunDetail = await resp.json()
      if (
        !isMountedRef.current ||
        detailSeqRef.current !== seq ||
        activeRepoIdRef.current !== repoAtStart ||
        detail.repository_id !== repoAtStart
      ) {
        return
      }
      setExecutionStatus(detail.status)
      setActiveRunId(detail.id)
      setRoutedAgent(detail.routed_agent)
      setRoutingReason(detail.routing_reason || null)
      setUsedRagBypass(Boolean(detail.used_rag_bypass))
      setEvidenceAvailable(Boolean(detail.evidence_available))
      setGrounded(Boolean(detail.grounded))
      setGroundingStatus(
        detail.grounding_status ||
          (detail.abstained ? 'abstained' : detail.grounded ? 'grounded' : 'ungrounded'),
      )
      setAbstained(Boolean(detail.abstained))
      setLogicalSteps(Number(detail.steps_executed || 0))
      setAnswer(detail.final_answer || detail.error_message || '')
      setFindings(detail.findings || [])
      setSteps(detail.steps || [])
      setSources(detail.sources || [])
      setRejectedCitations(detail.rejected_citations || [])
      setQuery(detail.query)
    } catch (err) {
      if (isAbortError(err)) return
      if (
        !isMountedRef.current ||
        detailSeqRef.current !== seq ||
        activeRepoIdRef.current !== repoAtStart
      ) {
        return
      }
      setHistoryError(err instanceof Error ? err.message : String(err))
    } finally {
      if (
        isMountedRef.current &&
        detailSeqRef.current === seq &&
        activeRepoIdRef.current === repoAtStart
      ) {
        setRunDetailLoading(false)
      }
    }
  }

  const handleDeleteRun = async (runId: string) => {
    const repoAtStart = activeRepoIdRef.current
    if (!repoAtStart) return
    const delSeq = ++deleteSeqRef.current

    setHistoryError(null)
    try {
      const resp = await authFetch(`/api/v1/agents/runs/${encodeURIComponent(runId)}`, {
        method: 'DELETE',
      })
      if (!resp.ok && resp.status !== 204) {
        const body = await resp.json().catch(() => ({}))
        throw new Error(body.detail || `Delete failed (${resp.status})`)
      }
      if (!isMountedRef.current || activeRepoIdRef.current !== repoAtStart) {
        return
      }
      if (activeRunId === runId && deleteSeqRef.current === delSeq) {
        clearCurrentOutput()
      }
      void loadRuns(repoAtStart)
    } catch (err) {
      if (!isMountedRef.current || activeRepoIdRef.current !== repoAtStart) return
      setHistoryError(err instanceof Error ? err.message : String(err))
    }
  }

  const handleRunAgent = async (e: React.FormEvent) => {
    e.preventDefault()
    const repoAtStart = activeRepoIdRef.current
    const cleanQuery = query.trim()
    if (!repoAtStart || !cleanQuery || streaming || streamAbortRef.current) return
    const controller = new AbortController()
    streamAbortRef.current = controller
    const seq = ++streamSeqRef.current

    setError(null)
    clearCurrentOutput()
    setStreaming(true)
    setExecutionStatus('running')
    let activeReader: ReadableStreamDefaultReader<Uint8Array> | null = null

    try {
      const resp = await authFetch('/api/v1/agents/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          repository_id: repoAtStart,
          query: cleanQuery,
          requested_agent: requestedAgent,
        }),
      })

      if (!resp.ok || !resp.body) {
        const errBody = await resp.json().catch(() => ({}))
        throw new Error(errBody.detail || `Agent stream request failed (${resp.status})`)
      }

      const reader = resp.body.getReader()
      activeReader = reader
      if (
        !isMountedRef.current ||
        streamSeqRef.current !== seq ||
        activeRepoIdRef.current !== repoAtStart
      ) {
        if (typeof reader.cancel === 'function') {
          await reader.cancel().catch(() => {})
        }
        return
      }
      streamReaderRef.current = reader
      const decoder = new TextDecoder()
      let buffer = ''
      let completed = false

      const processEventBlock = (block: string) => {
        if (
          !isMountedRef.current ||
          streamSeqRef.current !== seq ||
          activeRepoIdRef.current !== repoAtStart
        ) {
          return
        }
        const lines = block.split('\n')
        let eventName = 'message'
        let dataRaw = ''
        for (const line of lines) {
          if (line.startsWith('event:')) eventName = line.slice(6).trim()
          else if (line.startsWith('data:')) dataRaw += line.slice(5).trim()
        }
        if (!dataRaw) return

        let payload: Record<string, unknown> = {}
        try {
          payload = JSON.parse(dataRaw)
        } catch {
          return
        }

        if (eventName === 'metadata') {
          setRoutedAgent(String(payload.routed_agent || ''))
          setRoutingReason(String(payload.routing_reason || ''))
          setUsedRagBypass(Boolean(payload.used_rag_bypass))
        } else if (eventName === 'step') {
          const st = payload as unknown as AgentStep
          setSteps((prev) => [...prev, st])
        } else if (eventName === 'token') {
          const tok = String(payload.token || '')
          setAnswer((prev) => prev + tok)
        } else if (eventName === 'done') {
          completed = true
          setExecutionStatus(String(payload.status || 'completed'))
          setActiveRunId((payload.run_id as string | null) ?? null)
          setRoutedAgent(String(payload.routed_agent || ''))
          setRoutingReason(String(payload.routing_reason || ''))
          setUsedRagBypass(Boolean(payload.used_rag_bypass))
          setEvidenceAvailable(Boolean(payload.evidence_available ?? false))
          setGrounded(Boolean(payload.grounded ?? false))
          setGroundingStatus(
            String(
              payload.grounding_status ||
                (payload.abstained ? 'abstained' : payload.grounded ? 'grounded' : 'evidence_only'),
            ),
          )
          setAbstained(Boolean(payload.abstained ?? false))
          setLogicalSteps(Number(payload.steps_executed ?? 0))
          setAnswer(String(payload.answer || ''))
          setFindings(
            Array.isArray(payload.findings) ? (payload.findings as AgentStructuredFinding[]) : [],
          )
          setSteps(Array.isArray(payload.steps) ? (payload.steps as AgentStep[]) : [])
          setSources(
            Array.isArray(payload.sources) ? (payload.sources as AgentSourceReference[]) : [],
          )
          setRejectedCitations(
            Array.isArray(payload.rejected_citations)
              ? (payload.rejected_citations as string[])
              : [],
          )
          void loadRuns(repoAtStart)
        } else if (eventName === 'error') {
          completed = true
          setExecutionStatus('failed')
          setError(String(payload.detail || 'Agent execution error.'))
        }
      }

      while (true) {
        const { value, done } = await reader.read()
        if (done) break
        if (
          !isMountedRef.current ||
          streamSeqRef.current !== seq ||
          activeRepoIdRef.current !== repoAtStart
        ) {
          if (typeof reader.cancel === 'function') {
            await reader.cancel().catch(() => {})
          }
          return
        }
        buffer += decoder.decode(value, { stream: true })
        buffer = buffer.replace(/\r\n/g, '\n')
        const parts = buffer.split('\n\n')
        buffer = parts.pop() || ''
        for (const p of parts) {
          if (p.trim()) processEventBlock(p)
        }
      }
      buffer += decoder.decode()
      if (buffer.trim()) processEventBlock(buffer)
      if (!completed && isMountedRef.current && streamSeqRef.current === seq) {
        setExecutionStatus('interrupted')
        throw new Error('Execution interrupted. Review run history before starting another run.')
      }
    } catch (err) {
      if (isAbortError(err)) return
      if (
        !isMountedRef.current ||
        streamSeqRef.current !== seq ||
        activeRepoIdRef.current !== repoAtStart
      ) {
        return
      }
      setExecutionStatus((prev) => (prev === 'interrupted' ? prev : 'failed'))
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      if (streamAbortRef.current === controller) streamAbortRef.current = null
      if (activeReader && streamReaderRef.current === activeReader) {
        streamReaderRef.current = null
      }
      if (
        isMountedRef.current &&
        streamSeqRef.current === seq &&
        activeRepoIdRef.current === repoAtStart
      ) {
        setStreaming(false)
      }
    }
  }

  const activeRepo = repos.find((r) => r.id === selectedRepoId)
  const citedSources = sources.filter((s) => s.cited_in_answer)

  return (
    <section
      aria-label="Phase 6 AI Agents"
      className="agent-workbench rounded-xl border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900 p-6"
    >
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <div className="flex items-center gap-2">
          <Bot className="w-5 h-5 text-brand-600" />
          <h2 className="text-lg font-semibold text-surface-900 dark:text-surface-50">
            AI Agents (LangGraph Multi-Agent System)
          </h2>
        </div>
        <Button
          type="button"
          variant="outline"
          onClick={handleResetView}
          className="text-xs py-1 px-2.5 inline-flex items-center gap-1"
        >
          <RotateCcw className="w-3.5 h-3.5" /> New Analysis
        </Button>
      </div>

      <p className="evidence-note">
        Python redirect findings can misidentify fixed destinations as user-controlled. Check cited
        code before relying on a finding. Phase 6 evidence validation has a documented limitation.
      </p>
      <p role="status">Execution · {executionStatus}</p>
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">
        <div>
          <label
            htmlFor="agent-repo-select"
            className="block text-xs font-medium text-surface-500 mb-1"
          >
            Target Repository
          </label>
          <select
            id="agent-repo-select"
            value={selectedRepoId}
            disabled={lockRepository}
            onChange={(e) => handleSelectRepo(e.target.value)}
            className="w-full rounded-lg border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-800 px-3 py-2 text-sm text-surface-900 dark:text-surface-50"
          >
            <option value="">{lockRepository ? 'Repository unavailable' : 'Select repository'}</option>
            {repos.map((r) => (
              <option key={r.id} value={r.id}>
                {r.full_name} ({r.status} / emb: {r.embedding_status})
              </option>
            ))}
          </select>
        </div>

        <div>
          <label
            htmlFor="agent-mode-select"
            className="block text-xs font-medium text-surface-500 mb-1"
          >
            Agent Route / Specialist Mode
          </label>
          <select
            id="agent-mode-select"
            value={requestedAgent}
            disabled={streaming || initialMode !== 'auto'}
            onChange={(e) => setRequestedAgent(e.target.value)}
            className="w-full rounded-lg border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-800 px-3 py-2 text-sm text-surface-900 dark:text-surface-50"
          >
            {AGENT_MODES.map((m) => (
              <option key={m.value} value={m.value}>
                {m.label}
              </option>
            ))}
          </select>
        </div>
      </div>

      <p className="mode-purpose">
        {
          (
            {
              auto: 'Automatically routes your question to the supported workflow.',
              repo_analysis: 'Summarizes repository structure and implementation.',
              architecture: 'Explains architecture and module relationships.',
              documentation: 'Drafts documentation from code and docstrings.',
              bug_analysis: 'Reviews possible defects against available evidence.',
              security: 'Reviews trust boundaries, injection and authentication concerns.',
              general_rag: 'Answers directly through code retrieval.',
            } as Record<string, string>
          )[requestedAgent]
        }
      </p>
      <form onSubmit={handleRunAgent} className="flex gap-2 mb-4">
        <textarea
          rows={3}
          maxLength={4000}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Ask to explain architecture, find security issues, hunt bugs, generate docs..."
          aria-label="Agent analysis request"
          disabled={!selectedRepoId || streaming}
          className="flex-1 rounded-lg border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-800 px-3 py-2 text-sm text-surface-900 dark:text-surface-50"
        />
        <Button
          type="submit"
          disabled={!selectedRepoId || !query.trim() || streaming || activeRepo?.status !== 'ready'}
          className="text-xs px-4 py-2 inline-flex items-center gap-1.5"
        >
          <Send className="w-3.5 h-3.5" />
          {streaming ? 'Running...' : 'Run Agent'}
        </Button>
      </form>

      {streaming && (
        <button
          type="button"
          className="agent-stop"
          onClick={() => {
            streamSeqRef.current++
            streamAbortRef.current?.abort()
            streamAbortRef.current = null
            void streamReaderRef.current?.cancel().catch(() => {})
            setStreaming(false)
            setExecutionStatus('interrupted')
          }}
        >
          Stop execution
        </button>
      )}
      {error && (
        <div
          role="alert"
          className="mb-4 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700 flex items-center gap-2"
        >
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {(routedAgent || steps.length > 0 || answer) && (
        <div className="mb-5 rounded-lg border border-surface-200 dark:border-surface-700 bg-surface-50 dark:bg-surface-800/50 p-4 space-y-3">
          {routedAgent && (
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="inline-flex items-center gap-1 rounded-full bg-brand-50 text-brand-700 px-2.5 py-0.5 font-medium">
                <GitBranch className="w-3 h-3" /> Route: {routedAgent}
              </span>
              {usedRagBypass && (
                <span className="rounded-full bg-blue-50 text-blue-700 px-2.5 py-0.5 font-medium">
                  Direct RAG Bypass (Zero Agent Overhead)
                </span>
              )}
              {abstained ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 text-amber-800 px-2.5 py-0.5 font-medium">
                  <ShieldAlert className="w-3 h-3" /> Abstention (No Evidence)
                </span>
              ) : groundingStatus === 'grounded' && grounded ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-green-100 text-green-800 px-2.5 py-0.5 font-medium">
                  <CheckCircle2 className="w-3 h-3" /> Grounded
                </span>
              ) : groundingStatus === 'partially_grounded' ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 text-amber-800 px-2.5 py-0.5 font-medium">
                  <AlertCircle className="w-3 h-3" /> Partially Grounded
                </span>
              ) : groundingStatus === 'evidence_only' || evidenceAvailable ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-slate-200 text-slate-800 px-2.5 py-0.5 font-medium">
                  <AlertCircle className="w-3 h-3" /> Evidence Available (0 Citations)
                </span>
              ) : activeRunId ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-red-100 text-red-800 px-2.5 py-0.5 font-medium">
                  <AlertCircle className="w-3 h-3" /> Ungrounded
                </span>
              ) : null}
              {routingReason && <span className="text-surface-500">{routingReason}</span>}
            </div>
          )}

          {steps.length > 0 && (
            <div>
              <div className="text-xs font-semibold text-surface-600 dark:text-surface-300 mb-1.5">
                Execution Trace ({logicalSteps > 0 ? `${logicalSteps} logical steps, ` : ''}
                {steps.length} trace events)
              </div>
              <ol className="space-y-1 text-xs text-surface-600 dark:text-surface-300">
                {steps.map((s) => (
                  <motion.li
                    initial={reduced ? false : { opacity: 0.4, y: 3 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{ duration: reduced ? 0 : 0.15 }}
                    key={`${s.step_index}-${s.node_name}-${s.tool_name || ''}`}
                    className="agent-step flex items-start gap-2"
                  >
                    <span className="font-mono text-surface-400">
                      #{s.step_index} · {s.status} {s.agent_name ? '· ' + s.agent_name : ''}
                    </span>
                    <span className="font-medium text-surface-800 dark:text-surface-200">
                      {s.node_name}
                      {s.tool_name ? `.${s.tool_name}` : ''}
                    </span>
                    <span className="text-surface-500 flex-1">{s.summary}</span>
                    <span className="font-mono text-[11px] text-surface-400">{s.latency_ms}ms</span>
                    {s.tool_args_json && (
                      <details className="tool-arguments">
                        <summary>Tool arguments</summary>
                        <pre>{JSON.stringify(s.tool_args_json, null, 2)}</pre>
                      </details>
                    )}
                  </motion.li>
                ))}
              </ol>
            </div>
          )}

          {answer && (
            <div className="rounded-md bg-white dark:bg-surface-900 border border-surface-200 dark:border-surface-700 p-3 text-sm text-surface-800 dark:text-surface-100 whitespace-pre-wrap">
              <DocumentView text={answer} />
              {initialMode === 'documentation' && (
                <>
                  <button
                    className="copy-document"
                    onClick={async () => {
                      try {
                        await navigator.clipboard.writeText(answer)
                        setCopyNotice('Documentation copied.')
                      } catch {
                        setCopyNotice('Copy unavailable. Select the text to copy manually.')
                      }
                    }}
                  >
                    Copy documentation
                  </button>
                  <span role="status">{copyNotice}</span>
                </>
              )}
            </div>
          )}

          {!abstained && citedSources.length > 0 && (
            <div>
              <div className="text-xs font-semibold text-green-700 dark:text-green-400 mb-1 inline-flex items-center gap-1">
                <CheckCircle2 className="w-3.5 h-3.5" /> Validated Agent Citations (
                {citedSources.length})
              </div>
              <div className="flex flex-wrap gap-1.5">
                {citedSources.map((src) => (
                  <span
                    key={`cited-${src.rank}-${src.agent_name || ''}-${src.file_path}-${src.start_line}`}
                    className="inline-flex items-center gap-1 rounded bg-green-50 border border-green-200 px-2 py-0.5 text-xs font-mono text-green-800"
                  >
                    <FileCode2 className="w-3 h-3" />
                    {src.agent_name ? `[${src.agent_name}] ` : ''}
                    {src.file_path}:{src.start_line}-{src.end_line}
                  </span>
                ))}
              </div>
            </div>
          )}

          {findings.length > 0 && (
            <div>
              <div className="text-xs font-semibold text-surface-600 dark:text-surface-300 mb-1">
                Structured Findings ({findings.length})
              </div>
              <div className="space-y-1">
                {findings.map((f, fIdx) => (
                  <div
                    key={`finding-${fIdx}-${f.agent_name}-${f.category}`}
                    className="rounded border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900 px-2.5 py-1.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center gap-1.5 mb-0.5">
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                          f.category === 'confirmed_defect'
                            ? 'bg-red-100 text-red-800'
                            : f.category === 'evidence_supported'
                              ? 'bg-green-100 text-green-800'
                              : f.category === 'potential_issue'
                                ? 'bg-amber-100 text-amber-800'
                                : 'bg-surface-100 text-surface-700'
                        }`}
                      >
                        {f.category}
                      </span>
                      <span className="text-[10px] font-mono text-surface-500">
                        [{f.agent_name}]
                      </span>
                      <span
                        className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                          f.evidence_verified
                            ? 'bg-emerald-50 text-emerald-700'
                            : 'bg-amber-50 text-amber-700'
                        }`}
                      >
                        {f.evidence_verified
                          ? f.category === 'confirmed_defect'
                            ? 'Claim & Evidence Verified'
                            : 'Evidence Verified'
                          : 'Unconfirmed (Manual Review)'}
                      </span>
                      {f.cited_sources.length > 0 && (
                        <span className="text-[10px] font-mono text-surface-400">
                          {f.cited_sources.length} span(s) cited
                        </span>
                      )}
                    </div>
                    <div className="text-surface-800 dark:text-surface-200">{f.summary}</div>
                    <p>Severity: not provided by this API.</p>
                    {f.cited_sources.map((citation, i) => (
                      <p key={i} className="finding-citation">
                        {citation}
                        {sources
                          .filter(
                            (s) => citation === `[${s.file_path}:${s.start_line}-${s.end_line}]`,
                          )
                          .map(
                            (s) =>
                              onSource && (
                                <button
                                  key={s.rank}
                                  className="agent-open-source"
                                  onClick={() => onSource(selectedRepoId, s)}
                                >
                                  Open cited source
                                </button>
                              ),
                          )}
                      </p>
                    ))}
                    {f.rejected_citations.length > 0 && (
                      <p>Rejected citations: {f.rejected_citations.join(', ')}</p>
                    )}
                    {f.uncertainty_note && (
                      <div className="text-[11px] text-amber-700 mt-0.5">{f.uncertainty_note}</div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {rejectedCitations.length > 0 && (
            <div className="text-xs text-amber-700">
              Rejected non-prompt / unverified citations: {rejectedCitations.join(', ')}
            </div>
          )}

          {sources.length > 0 && (
            <div>
              <div className="text-xs font-semibold text-surface-500 mb-1">
                Inspected Evidence & Provenance ({sources.length})
              </div>
              <div className="space-y-1.5">
                {sources.map((src) => {
                  const k = `${src.rank}-${src.file_path}-${src.start_line}-${src.end_line}`
                  const isOpen = expandedSnippetKey === k
                  return (
                    <div
                      key={k}
                      className="rounded border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900 p-2 text-xs"
                    >
                      <button
                        type="button"
                        onClick={() => setExpandedSnippetKey(isOpen ? null : k)}
                        className="w-full flex flex-wrap items-center justify-between gap-2 text-left"
                      >
                        <span className="font-mono text-surface-800 dark:text-surface-200">
                          [Source {src.rank}] {src.file_path}:{src.start_line}-{src.end_line}
                          {src.symbol_name ? ` (${src.symbol_name})` : ''}
                        </span>
                        <span className="flex items-center gap-1.5">
                          {src.agent_name && (
                            <span className="rounded bg-purple-50 px-1.5 py-0.5 text-[10px] font-medium text-purple-700">
                              {src.agent_name}
                            </span>
                          )}
                          {src.source_tool && (
                            <span className="rounded bg-surface-100 px-1.5 py-0.5 text-[10px] text-surface-600">
                              {src.source_tool}
                            </span>
                          )}
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                              src.included_in_prompt === true
                                ? 'bg-blue-50 text-blue-700'
                                : 'bg-surface-100 text-surface-600'
                            }`}
                          >
                            {src.included_in_prompt === true
                              ? 'included in prompt'
                              : src.included_in_prompt === false
                                ? 'excluded by prompt budget'
                                : 'provenance unrecorded'}
                          </span>
                        </span>
                      </button>
                      {onSource && (
                        <button
                          className="agent-open-source"
                          type="button"
                          onClick={() => onSource(selectedRepoId, src)}
                        >
                          Open {src.file_path}:{src.start_line}–{src.end_line} in Code Explorer
                        </button>
                      )}
                      {isOpen && src.snippet && (
                        <pre className="mt-2 overflow-x-auto rounded bg-surface-950 p-2 text-[11px] text-surface-100">
                          {src.snippet}
                        </pre>
                      )}
                    </div>
                  )
                })}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Persisted Agent Run History */}
      <div className="border-t border-surface-200 dark:border-surface-800 pt-4">
        <div className="flex items-center justify-between mb-2">
          <div className="inline-flex items-center gap-1.5 text-xs font-semibold text-surface-600 dark:text-surface-300">
            <History className="w-3.5 h-3.5" /> Agent Execution History
          </div>
          {runsLoading && <span className="text-xs text-surface-400">Loading history...</span>}
          {runDetailLoading && (
            <span className="text-xs text-surface-400">Loading run details...</span>
          )}
        </div>

        {historyError && <div className="text-xs text-red-600 mb-2">{historyError}</div>}

        {!runsLoading && runs.length === 0 && (
          <div className="text-xs text-surface-400">
            {selectedRepoId
              ? 'No saved agent runs for this repository yet.'
              : 'Select a repository to view saved agent runs.'}
          </div>
        )}

        <ul className="space-y-1.5">
          {runs.map((r) => (
            <li
              key={r.id}
              className={`flex items-center justify-between gap-2 rounded border px-2.5 py-1.5 text-xs ${
                activeRunId === r.id
                  ? 'border-brand-500 bg-brand-50/40 dark:bg-brand-900/20'
                  : 'border-surface-200 dark:border-surface-700'
              }`}
            >
              <button
                type="button"
                onClick={() => void handleLoadRun(r.id)}
                className="flex-1 text-left truncate text-surface-800 dark:text-surface-200"
              >
                <span className="font-semibold text-brand-700 dark:text-brand-400 mr-1.5">
                  [{r.routed_agent}]
                </span>
                {r.query}
              </button>
              <span className="font-mono text-[11px] text-surface-400 shrink-0">
                {r.status} · {r.steps_executed} steps
              </span>
              <button
                type="button"
                aria-label={`Delete run ${r.query}`}
                onClick={() => void handleDeleteRun(r.id)}
                className="text-surface-400 hover:text-red-600 p-1"
              >
                <Trash2 className="w-3.5 h-3.5" />
              </button>
            </li>
          ))}
        </ul>
      </div>
    </section>
  )
}

export default AgentWorkflowPanel

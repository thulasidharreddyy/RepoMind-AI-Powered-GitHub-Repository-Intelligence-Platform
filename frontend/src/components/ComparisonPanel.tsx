import React, { useCallback, useEffect, useRef, useState } from 'react'
import {
  GitCompare,
  Send,
  History,
  Trash2,
  CheckCircle2,
  ShieldAlert,
  AlertCircle,
  RotateCcw,
  XCircle,
} from 'lucide-react'
import Button from '@/components/ui/Button'
import { authFetch } from '@/utils/authFetch'
import { current, type Identity } from '@/utils/useSession'
import '../comparison/comparison.css'

interface RepositorySummary {
  id: string
  full_name: string
  status: string
  embedding_status: string
  embedded_units_count?: number
}

interface ComparisonRepoMetrics {
  repository_id?: string | null
  repository_side: string
  full_name: string
  default_branch?: string | null
  total_files: number
  parsed_files: number
  skipped_files: number
  error_files: number
  total_code_units: number
  languages: Record<string, number>
  unit_types: Record<string, number>
  top_directories: Record<string, number>
  docstring_coverage_pct: number
  detected_manifests: string[]
  top_imports: string[]
  detected_frameworks: string[]
}

interface ComparisonAxisSection {
  dimension: string
  summary: string
  repo_a_highlights: string[]
  repo_b_highlights: string[]
  key_differences: string[]
  cited_sources_a: string[]
  cited_sources_b: string[]
}

interface ComparisonStructuredResult {
  overview: string
  axes: ComparisonAxisSection[]
  similarities: string[]
  differences: string[]
  tradeoffs: string[]
}

interface ComparisonSourceReference {
  id?: string | null
  repository_id?: string | null
  code_unit_id?: string | null
  repository_side: 'A' | 'B' | string
  rank: number
  file_path: string
  language?: string | null
  unit_type?: string | null
  symbol_name?: string | null
  start_line: number
  end_line: number
  similarity_score: number
  snippet?: string | null
  included_in_prompt?: boolean | null
  cited_in_answer: boolean
}

interface ComparisonSummary {
  id: string
  repository_a_id?: string | null
  repository_b_id?: string | null
  repository_a_full_name: string
  repository_b_full_name: string
  query: string
  focus_areas: string[]
  status: string
  evidence_available: boolean
  grounded: boolean
  grounding_status: string
  abstained: boolean
  model_name?: string | null
  total_latency_ms?: number | null
  created_at: string
  completed_at?: string | null
}

interface ComparisonDetail extends ComparisonSummary {
  embedding_model?: string | null
  summary_markdown?: string | null
  error_message?: string | null
  prompt_tokens?: number | null
  completion_tokens?: number | null
  repo_a_metrics?: ComparisonRepoMetrics | null
  repo_b_metrics?: ComparisonRepoMetrics | null
  comparison_result?: ComparisonStructuredResult | null
  repo_a_validated_citations_count: number
  repo_b_validated_citations_count: number
  rejected_citations: string[]
  sources: ComparisonSourceReference[]
}

const FOCUS_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'tech_stack', label: 'Tech Stack' },
  { value: 'file_structure', label: 'File Structure' },
  { value: 'architecture', label: 'Architecture' },
  { value: 'conventions', label: 'Conventions' },
]

const isAbortError = (err: unknown): boolean =>
  typeof err === 'object' && err !== null && (err as { name?: string }).name === 'AbortError'

export const ComparisonPanel: React.FC<{
  initialRepoId?: string | null
  session?: Identity
  onOpenSource?: (repoId: string, source: { file_path: string; start_line: number; end_line: number }) => void
}> = ({ initialRepoId = null, session, onOpenSource }) => {
  const preferredRepoRef = useRef(initialRepoId)
  const [repos, setRepos] = useState<RepositorySummary[]>([])
  const [reposLoading, setReposLoading] = useState(true)
  const [reposError, setReposError] = useState(false)
  const [repoAId, setRepoAId] = useState<string>('')
  const [repoBId, setRepoBId] = useState<string>('')
  const [focusAreas, setFocusAreas] = useState<string[]>([
    'tech_stack',
    'file_structure',
    'architecture',
    'conventions',
  ])
  const [query, setQuery] = useState<string>('')
  const [streaming, setStreaming] = useState(false)
  const [stageMessage, setStageMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const [activeComparisonId, setActiveComparisonId] = useState<string | null>(null)
  const [resultStatus, setResultStatus] = useState<string | null>(null)
  const [activePairNames, setActivePairNames] = useState<{ a: string; b: string } | null>(null)
  const [resultPair, setResultPair] = useState<{ a?: string | null; b?: string | null } | null>(null)
  const [evidenceAvailable, setEvidenceAvailable] = useState(false)
  const [grounded, setGrounded] = useState(false)
  const [groundingStatus, setGroundingStatus] = useState<string>('ungrounded')
  const [abstained, setAbstained] = useState(false)
  const [metricsA, setMetricsA] = useState<ComparisonRepoMetrics | null>(null)
  const [metricsB, setMetricsB] = useState<ComparisonRepoMetrics | null>(null)
  const [structuredResult, setStructuredResult] = useState<ComparisonStructuredResult | null>(null)
  const [narrative, setNarrative] = useState<string>('')
  const [sources, setSources] = useState<ComparisonSourceReference[]>([])
  const [rejectedCitations, setRejectedCitations] = useState<string[]>([])
  const [repoACitedCount, setRepoACitedCount] = useState<number>(0)
  const [repoBCitedCount, setRepoBCitedCount] = useState<number>(0)
  const [expandedSnippetKey, setExpandedSnippetKey] = useState<string | null>(null)

  const [history, setHistory] = useState<ComparisonSummary[]>([])
  const [historyLoading, setHistoryLoading] = useState(false)
  const [detailLoading, setDetailLoading] = useState(false)
  const [historyError, setHistoryError] = useState<string | null>(null)

  const isMountedRef = useRef(true)
  const reposAbortRef = useRef<AbortController | null>(null)
  const deleteAbortRef = useRef<AbortController | null>(null)
  const reposSeqRef = useRef(0)
  const listSeqRef = useRef(0)
  const detailSeqRef = useRef(0)
  const streamSeqRef = useRef(0)
  const deleteSeqRef = useRef(0)

  const streamAbortRef = useRef<AbortController | null>(null)
  const detailAbortRef = useRef<AbortController | null>(null)
  const listAbortRef = useRef<AbortController | null>(null)
  const streamReaderRef = useRef<ReadableStreamDefaultReader<Uint8Array> | null>(null)
  const ownsView = useCallback(
    () => isMountedRef.current && (!session || current(session)),
    [session],
  )

  const clearCurrentOutput = useCallback(() => {
    setActiveComparisonId(null)
    setResultStatus(null)
    setActivePairNames(null)
    setResultPair(null)
    setStageMessage(null)
    setEvidenceAvailable(false)
    setGrounded(false)
    setGroundingStatus('ungrounded')
    setAbstained(false)
    setMetricsA(null)
    setMetricsB(null)
    setStructuredResult(null)
    setNarrative('')
    setSources([])
    setRejectedCitations([])
    setRepoACitedCount(0)
    setRepoBCitedCount(0)
    setExpandedSnippetKey(null)
  }, [])

  const invalidateInFlightRequests = useCallback(() => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null
    const reader = streamReaderRef.current
    if (reader && typeof reader.cancel === 'function') {
      void reader.cancel().catch(() => {})
    }
    streamReaderRef.current = null
    detailAbortRef.current?.abort()
    detailAbortRef.current = null
    streamSeqRef.current += 1
    detailSeqRef.current += 1
  }, [])

  useEffect(() => {
    isMountedRef.current = true
    return () => {
      isMountedRef.current = false
      invalidateInFlightRequests()
      listAbortRef.current?.abort()
      reposAbortRef.current?.abort()
      deleteAbortRef.current?.abort()
    }
  }, [invalidateInFlightRequests])

  const loadHistory = useCallback(async () => {
    if (!ownsView()) return
    listAbortRef.current?.abort()
    const controller = new AbortController()
    listAbortRef.current = controller
    const seq = ++listSeqRef.current

    setHistoryLoading(true)
    setHistoryError(null)
    try {
      const resp = await authFetch('/api/v1/comparisons', { signal: controller.signal })
      if (!resp.ok) {
        throw new Error(`Failed to fetch comparison history (${resp.status})`)
      }
      const data: ComparisonSummary[] = await resp.json()
      if (!ownsView() || controller.signal.aborted || listSeqRef.current !== seq) return
      setHistory(Array.isArray(data) ? data : [])
    } catch (err) {
      if (isAbortError(err)) return
      if (!ownsView() || controller.signal.aborted || listSeqRef.current !== seq) return
      setHistoryError(err instanceof Error ? err.message : String(err))
    } finally {
      if (ownsView() && !controller.signal.aborted && listSeqRef.current === seq) {
        setHistoryLoading(false)
      }
    }
  }, [ownsView])

  const fetchRepos = useCallback(async () => {
    if (!ownsView()) return
    reposAbortRef.current?.abort()
    const controller = new AbortController()
    reposAbortRef.current = controller
    const seq = ++reposSeqRef.current
    const valid = () => ownsView() && !controller.signal.aborted && reposSeqRef.current === seq
    setReposLoading(true)
    setReposError(false)
    try {
      const resp = await authFetch('/api/v1/repositories', { signal: controller.signal })
      if (!resp.ok) throw new Error('Repositories unavailable')
      const data: RepositorySummary[] = await resp.json()
      if (!valid()) return
      setRepos(data)
      const ready = data.filter((repo) => repo.status === 'ready')
      const a = data.find((repo) => repo.id === preferredRepoRef.current) ?? ready[0] ?? data[0]
      const b = ready.find((repo) => repo.id !== a?.id) ?? data.find((repo) => repo.id !== a?.id)
      setRepoAId(a?.id ?? '')
      setRepoBId(b?.id ?? '')
    } catch {
      if (valid()) setReposError(true)
    } finally {
      if (valid()) setReposLoading(false)
    }
  }, [ownsView])

  useEffect(() => {
    void fetchRepos()
    void loadHistory()
  }, [fetchRepos, loadHistory])

  const applyDetailPayload = useCallback(
    (detail: ComparisonDetail, preserveMetricsOnMissing = false) => {
      setActiveComparisonId(detail.id)
      setResultStatus(detail.status)
      setResultPair({ a: detail.repository_a_id, b: detail.repository_b_id })
      setActivePairNames({
        a: detail.repository_a_full_name,
        b: detail.repository_b_full_name,
      })
      setEvidenceAvailable(Boolean(detail.evidence_available))
      setGrounded(Boolean(detail.grounded))
      setGroundingStatus(
        String(
          detail.grounding_status ||
            (detail.abstained ? 'abstained' : detail.grounded ? 'grounded' : 'ungrounded')
        )
      )
      setAbstained(Boolean(detail.abstained))
      setMetricsA((prev) =>
        detail.repo_a_metrics !== undefined && detail.repo_a_metrics !== null
          ? detail.repo_a_metrics
          : preserveMetricsOnMissing
            ? prev
            : null
      )
      setMetricsB((prev) =>
        detail.repo_b_metrics !== undefined && detail.repo_b_metrics !== null
          ? detail.repo_b_metrics
          : preserveMetricsOnMissing
            ? prev
            : null
      )
    setStructuredResult(detail.comparison_result ?? null)
    setNarrative(detail.summary_markdown || detail.error_message || '')
    if (detail.error_message && detail.summary_markdown) setError(detail.error_message)
    const srcs = Array.isArray(detail.sources) ? detail.sources : []
    setSources(srcs)
    setRepoACitedCount(
      typeof detail.repo_a_validated_citations_count === 'number'
        ? detail.repo_a_validated_citations_count
        : srcs.filter((s) => s.repository_side === 'A' && s.cited_in_answer).length
    )
    setRepoBCitedCount(
      typeof detail.repo_b_validated_citations_count === 'number'
        ? detail.repo_b_validated_citations_count
        : srcs.filter((s) => s.repository_side === 'B' && s.cited_in_answer).length
    )
    setRejectedCitations(
      Array.isArray(detail.rejected_citations) ? detail.rejected_citations : []
    )
    setStageMessage(null)
  },
  []
  )

  const handleResetView = () => {
    const cancelled = Boolean(streamAbortRef.current)
    invalidateInFlightRequests()
    setStreaming(false)
    setDetailLoading(false)
    clearCurrentOutput()
    setError(cancelled ? 'Comparison cancelled. Refresh history to see its saved status.' : null)
  }

  const handleToggleFocus = (dim: string) => {
    setFocusAreas((prev) => {
      if (prev.includes(dim)) {
        if (prev.length === 1) return prev
        return prev.filter((item) => item !== dim)
      }
      return [...prev, dim]
    })
  }

  const handleLoadComparison = async (comparisonId: string) => {
    if (!ownsView() || streamAbortRef.current || deleteAbortRef.current) return
    detailAbortRef.current?.abort()
    const controller = new AbortController()
    detailAbortRef.current = controller
    const seq = ++detailSeqRef.current

    setDetailLoading(true)
    setHistoryError(null)
    setError(null)
    try {
      const resp = await authFetch(`/api/v1/comparisons/${encodeURIComponent(comparisonId)}`, {
        signal: controller.signal,
      })
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}))
        throw new Error(body.detail || `Failed to load comparison (${resp.status})`)
      }
      const detail: ComparisonDetail = await resp.json()
      if (!ownsView() || controller.signal.aborted || detailSeqRef.current !== seq) return
      applyDetailPayload(detail)
      setQuery(detail.query || '')
      setRepoAId(detail.repository_a_id ?? '')
      setRepoBId(detail.repository_b_id ?? '')
      const savedFocus = detail.focus_areas.filter((area) => FOCUS_OPTIONS.some((opt) => opt.value === area))
      if (savedFocus.length) setFocusAreas(savedFocus)
    } catch (err) {
      if (isAbortError(err)) return
      if (!ownsView() || controller.signal.aborted || detailSeqRef.current !== seq) return
      setHistoryError(err instanceof Error ? err.message : String(err))
    } finally {
      if (ownsView() && !controller.signal.aborted && detailSeqRef.current === seq) {
        detailAbortRef.current = null
        setDetailLoading(false)
      }
    }
  }

  const handleDeleteComparison = async (comparisonId: string) => {
    if (!ownsView() || detailAbortRef.current || streamAbortRef.current || deleteAbortRef.current) return
    const controller = new AbortController()
    deleteAbortRef.current = controller
    const delSeq = ++deleteSeqRef.current
    setHistoryError(null)
    try {
      const resp = await authFetch(`/api/v1/comparisons/${encodeURIComponent(comparisonId)}`, {
        method: 'DELETE',
        signal: controller.signal,
      })
      if (!resp.ok && resp.status !== 204) {
        const body = await resp.json().catch(() => ({}))
        throw new Error(body.detail || `Delete failed (${resp.status})`)
      }
      if (!ownsView() || controller.signal.aborted) return
      if (activeComparisonId === comparisonId && deleteSeqRef.current === delSeq) {
        clearCurrentOutput()
      }
      void loadHistory()
    } catch (err) {
      if (!ownsView() || controller.signal.aborted) return
      setHistoryError(err instanceof Error ? err.message : String(err))
    } finally {
      if (deleteAbortRef.current === controller) deleteAbortRef.current = null
    }
  }

  const handleRunComparison = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!ownsView() || sameRepoSelected || pairNotReady || streamAbortRef.current || deleteAbortRef.current) return

    invalidateInFlightRequests()
    const controller = new AbortController()
    streamAbortRef.current = controller
    const seq = ++streamSeqRef.current
    const valid = () => ownsView() && !controller.signal.aborted && streamSeqRef.current === seq

    setError(null)
    clearCurrentOutput()
    setDetailLoading(false)
    setStreaming(true)
    setStageMessage('Validating repositories and preparing parallel retrieval...')
    let activeReader: ReadableStreamDefaultReader<Uint8Array> | null = null

    try {
      const resp = await authFetch('/api/v1/comparisons/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          repository_a_id: repoAId,
          repository_b_id: repoBId,
          query: query.trim() ? query.trim() : null,
          focus_areas: focusAreas,
        }),
      })

      if (!resp.ok || !resp.body) {
        const errBody = await resp.json().catch(() => ({}))
        throw new Error(errBody.detail || `Comparison request failed (${resp.status})`)
      }

      const reader = resp.body.getReader()
      activeReader = reader
      if (!valid()) {
        if (typeof reader.cancel === 'function') {
          await reader.cancel().catch(() => {})
        }
        return
      }
      streamReaderRef.current = reader
      const decoder = new TextDecoder()
      let buffer = ''
      let terminal = false

      const processEventBlock = (block: string) => {
        if (!valid() || terminal) return
        const lines = block.split(/\r?\n/)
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
          setActiveComparisonId((payload.comparison_id as string | null) ?? null)
          setActivePairNames({
            a: String(payload.repository_a_full_name || 'Repository A'),
            b: String(payload.repository_b_full_name || 'Repository B'),
          })
        } else if (eventName === 'stage') {
          setStageMessage(String(payload.message || payload.stage || ''))
        } else if (eventName === 'metrics') {
          setMetricsA((payload.repo_a_metrics as ComparisonRepoMetrics) ?? null)
          setMetricsB((payload.repo_b_metrics as ComparisonRepoMetrics) ?? null)
        } else if (eventName === 'token') {
          const tok = String(payload.token || '')
          setNarrative((prev) => prev + tok)
        } else if (eventName === 'done') {
          terminal = true
          applyDetailPayload(payload as unknown as ComparisonDetail, true)
        } else if (eventName === 'error') {
          terminal = true
          setError(String(payload.detail || 'Comparison execution error.'))
          setStageMessage(null)
        }
      }

      while (!terminal) {
        const { value, done } = await reader.read()
        if (done) break
        if (!valid()) {
          if (typeof reader.cancel === 'function') {
            await reader.cancel().catch(() => {})
          }
          return
        }
        buffer += decoder.decode(value, { stream: true })
        const parts = buffer.split(/\r?\n\r?\n/)
        buffer = parts.pop() || ''
        for (const p of parts) {
          if (p.trim()) processEventBlock(p)
        }
      }
      buffer += decoder.decode()
      if (buffer.trim()) processEventBlock(buffer)
      if (valid() && !terminal) throw new Error('Comparison interrupted before the server sent a result.')
    } catch (err) {
      if (isAbortError(err)) return
      if (!valid()) return
      setError(err instanceof Error ? err.message : String(err))
      setStageMessage(null)
    } finally {
      if (activeReader && streamReaderRef.current === activeReader) {
        streamReaderRef.current = null
        void activeReader.cancel().catch(() => {})
      }
      if (streamAbortRef.current === controller) streamAbortRef.current = null
      if (valid()) {
        setStreaming(false)
        void loadHistory()
      }
    }
  }

  const repoA = repos.find((r) => r.id === repoAId)
  const repoB = repos.find((r) => r.id === repoBId)
  const sameRepoSelected = Boolean(repoAId && repoBId && repoAId === repoBId)
  const pairNotReady =
    !repoA || !repoB || repoA.status !== 'ready' || repoB.status !== 'ready'

  const citedA = sources.filter((s) => s.repository_side === 'A' && s.cited_in_answer)
  const citedB = sources.filter((s) => s.repository_side === 'B' && s.cited_in_answer)
  const sourcesA = sources.filter((s) => s.repository_side === 'A')
  const sourcesB = sources.filter((s) => s.repository_side === 'B')

  const hasResultOutput = Boolean(
    activeComparisonId || metricsA || metricsB || narrative || structuredResult || stageMessage
  )

  const citationText = (source: ComparisonSourceReference) =>
    `[${source.repository_side}:${source.file_path}:${source.start_line}-${source.end_line}]`
  const renderCitation = (source: ComparisonSourceReference, key: string | number) => {
    const repoId = source.repository_side === 'A' ? resultPair?.a : resultPair?.b
    const path = source.file_path
    if (
      !onOpenSource || !repoId || !repos.some((r) => r.id === repoId) ||
      (source.repository_id && source.repository_id !== repoId) ||
      !path || path.includes(':') || path.includes('\\') ||
      Array.from(path).some((char) => char.charCodeAt(0) < 32) ||
      path.split('/').some((p) => !p || p === '.' || p === '..') ||
      !Number.isSafeInteger(source.start_line) || !Number.isSafeInteger(source.end_line) ||
      source.start_line < 1 || source.end_line < source.start_line
    ) {
      return <span key={key} title="Source unavailable">{citationText(source)}</span>
    }
    return (
      <button
        key={key}
        type="button"
        className="comparison-citation-link"
        onClick={() => ownsView() && onOpenSource(repoId, source)}
      >
        {citationText(source)}
      </button>
    )
  }
  const verifiedCitations = new Map([...citedA, ...citedB].map((source) => [citationText(source), source]))
  const renderNarrative = (value: string) =>
    value.split(/(\[[AB]:[^\]\n]+:\d+-\d+\])/g).map((part, index) => {
      const source = verifiedCitations.get(part)
      return source && !streaming ? renderCitation(source, index) : part
    })

  return (
    <section
      aria-label="Phase 7 Multi-Repository Comparison"
      className="comparison-panel rounded-xl border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900 p-6"
    >
      <div className="flex flex-wrap items-center justify-between gap-3 mb-4">
        <div className="flex items-center gap-2">
          <GitCompare className="w-5 h-5 text-brand-600" />
          <h2 className="text-lg font-semibold text-surface-900 dark:text-surface-50">
            Comparison setup
          </h2>
        </div>
        <div className="flex items-center gap-2">
          {streaming && (
            <Button
              type="button"
              variant="outline"
              onClick={handleResetView}
              className="text-xs py-1 px-2.5 inline-flex items-center gap-1 text-red-600 border-red-200"
            >
              <XCircle className="w-3.5 h-3.5" /> Cancel Comparison
            </Button>
          )}
          <Button
            type="button"
            variant="outline"
            onClick={handleResetView}
            className="text-xs py-1 px-2.5 inline-flex items-center gap-1"
          >
            <RotateCcw className="w-3.5 h-3.5" /> New Comparison
          </Button>
        </div>
      </div>

      {reposLoading && <p role="status">Loading connected repositories…</p>}
      {reposError && <p role="alert">Repositories unavailable. <button type="button" className="comparison-citation-link" onClick={fetchRepos}>Retry</button></p>}
      {!reposLoading && !reposError && repos.length < 2 && (
        <p>Connect at least two repositories to start a comparison.</p>
      )}
      <form onSubmit={handleRunComparison} className="space-y-3 mb-5">
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          <div>
            <label
              htmlFor="compare-repo-a"
              className="block text-xs font-medium text-surface-500 mb-1"
            >
              Repository A
            </label>
            <select
              id="compare-repo-a"
              value={repoAId}
              disabled={streaming || reposLoading || reposError}
              onChange={(e) => setRepoAId(e.target.value)}
              className="w-full rounded-lg border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-800 px-3 py-2 text-sm text-surface-900 dark:text-surface-50"
            >
              <option value="">-- Select Repository A --</option>
              {repos.map((r) => (
                <option key={`a-${r.id}`} value={r.id} disabled={r.id === repoBId}>
                  {r.full_name} ({r.status} / emb: {r.embedding_status})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label
              htmlFor="compare-repo-b"
              className="block text-xs font-medium text-surface-500 mb-1"
            >
              Repository B
            </label>
            <select
              id="compare-repo-b"
              value={repoBId}
              disabled={streaming || reposLoading || reposError}
              onChange={(e) => setRepoBId(e.target.value)}
              className="w-full rounded-lg border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-800 px-3 py-2 text-sm text-surface-900 dark:text-surface-50"
            >
              <option value="">-- Select Repository B --</option>
              {repos.map((r) => (
                <option key={`b-${r.id}`} value={r.id} disabled={r.id === repoAId}>
                  {r.full_name} ({r.status} / emb: {r.embedding_status})
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <span className="text-xs font-medium text-surface-500">Focus dimensions:</span>
          {FOCUS_OPTIONS.map((opt) => (
            <label
              key={opt.value}
              className="inline-flex items-center gap-1.5 text-xs text-surface-700 dark:text-surface-300 cursor-pointer"
            >
              <input
                type="checkbox"
                checked={focusAreas.includes(opt.value)}
                disabled={streaming}
                onChange={() => handleToggleFocus(opt.value)}
                className="rounded border-surface-300"
              />
              {opt.label}
            </label>
          ))}
        </div>

        <div className="comparison-query flex flex-wrap gap-2">
          <input
            type="text"
            maxLength={4000}
            value={query}
            disabled={streaming}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Optional comparison focus (e.g., Compare routing, concurrency locks, and error handling)..."
            aria-label="Comparison focus query"
            className="flex-1 rounded-lg border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-800 px-3 py-2 text-sm text-surface-900 dark:text-surface-50"
          />
          <Button
            type="submit"
            disabled={sameRepoSelected || pairNotReady || streaming || detailLoading || reposLoading || reposError}
            className="text-xs px-4 py-2 inline-flex items-center gap-1.5"
          >
            <Send className="w-3.5 h-3.5" />
            {streaming ? 'Comparing...' : 'Compare Repositories'}
          </Button>
        </div>

        {sameRepoSelected && (
          <div className="text-xs text-amber-700">
            Select two distinct repositories to compare side-by-side.
          </div>
        )}
      </form>

      {error && (
        <div
          role="alert"
          className="mb-4 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-700 flex items-center gap-2"
        >
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {hasResultOutput && (
        <div className="mb-6 rounded-lg border border-surface-200 dark:border-surface-700 bg-surface-50 dark:bg-surface-800/50 p-4 space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            {activePairNames && (
              <span className="inline-flex items-center gap-1 rounded-full bg-brand-50 text-brand-700 px-2.5 py-0.5 font-medium">
                <GitCompare className="w-3 h-3" /> A: {activePairNames.a} vs B: {activePairNames.b}
              </span>
            )}
            {stageMessage && (
              <span role="status" className="rounded-full bg-blue-50 text-blue-700 px-2.5 py-0.5 font-medium">
                {stageMessage}
              </span>
            )}
            {!streaming && !error && (
              abstained ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 text-amber-800 px-2.5 py-0.5 font-medium">
                  <ShieldAlert className="w-3 h-3" /> Abstention (No Evidence)
                </span>
              ) : groundingStatus === 'grounded' && grounded ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-green-100 text-green-800 px-2.5 py-0.5 font-medium">
                  <CheckCircle2 className="w-3 h-3" /> Grounded (Both Repos Cited)
                </span>
              ) : groundingStatus === 'partially_grounded' ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 text-amber-800 px-2.5 py-0.5 font-medium">
                  <AlertCircle className="w-3 h-3" /> Partially Grounded
                </span>
              ) : groundingStatus === 'evidence_only' ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-slate-200 text-slate-800 px-2.5 py-0.5 font-medium">
                  <AlertCircle className="w-3 h-3" /> Evidence Only
                </span>
              ) : activeComparisonId ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-red-100 text-red-800 px-2.5 py-0.5 font-medium">
                  <AlertCircle className="w-3 h-3" /> Ungrounded
                </span>
              ) : null
            )}
            {evidenceAvailable && <span>Evidence available</span>}
            {resultStatus && <span className="font-mono">{resultStatus.replace(/_/g, ' ')}</span>}
            {(repoACitedCount > 0 || repoBCitedCount > 0) && (
              <span className="font-mono text-[11px] text-surface-500">
                Verified refs — A: {repoACitedCount} · B: {repoBCitedCount}
              </span>
            )}
          </div>

          {metricsA && metricsB && (
            <div className="overflow-x-auto rounded border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900">
              <table className="w-full text-xs text-left">
                <thead className="bg-surface-100 dark:bg-surface-800 text-surface-600 dark:text-surface-300">
                  <tr>
                    <th className="px-3 py-2 font-semibold">Metric</th>
                    <th className="px-3 py-2 font-semibold">Repo A ({metricsA.full_name})</th>
                    <th className="px-3 py-2 font-semibold">Repo B ({metricsB.full_name})</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-surface-200 dark:divide-surface-800">
                  <tr>
                    <td className="px-3 py-1.5 text-surface-500">Files (Parsed / Total)</td>
                    <td className="px-3 py-1.5 font-mono">{metricsA.parsed_files} / {metricsA.total_files}</td>
                    <td className="px-3 py-1.5 font-mono">{metricsB.parsed_files} / {metricsB.total_files}</td>
                  </tr>
                  <tr>
                    <td className="px-3 py-1.5 text-surface-500">Extracted Code Units</td>
                    <td className="px-3 py-1.5 font-mono">{metricsA.total_code_units}</td>
                    <td className="px-3 py-1.5 font-mono">{metricsB.total_code_units}</td>
                  </tr>
                  <tr>
                    <td className="px-3 py-1.5 text-surface-500">Languages</td>
                    <td className="px-3 py-1.5 font-mono">
                      {Object.entries(metricsA.languages || {}).map(([k, v]) => `${k}:${v}`).join(', ') || '—'}
                    </td>
                    <td className="px-3 py-1.5 font-mono">
                      {Object.entries(metricsB.languages || {}).map(([k, v]) => `${k}:${v}`).join(', ') || '—'}
                    </td>
                  </tr>
                  <tr>
                    <td className="px-3 py-1.5 text-surface-500">Frameworks / Imports</td>
                    <td className="px-3 py-1.5">
                      {(metricsA.detected_frameworks?.length ? metricsA.detected_frameworks : metricsA.top_imports?.slice(0, 6))?.join(', ') || '—'}
                    </td>
                    <td className="px-3 py-1.5">
                      {(metricsB.detected_frameworks?.length ? metricsB.detected_frameworks : metricsB.top_imports?.slice(0, 6))?.join(', ') || '—'}
                    </td>
                  </tr>
                  <tr>
                    <td className="px-3 py-1.5 text-surface-500">Docstring Coverage</td>
                    <td className="px-3 py-1.5 font-mono">{metricsA.docstring_coverage_pct}%</td>
                    <td className="px-3 py-1.5 font-mono">{metricsB.docstring_coverage_pct}%</td>
                  </tr>
                  <tr>
                    <td className="px-3 py-1.5 text-surface-500">Manifests</td>
                    <td className="px-3 py-1.5 font-mono">{metricsA.detected_manifests?.join(', ') || '—'}</td>
                    <td className="px-3 py-1.5 font-mono">{metricsB.detected_manifests?.join(', ') || '—'}</td>
                  </tr>
                  {([
                    ['Default branch', (metrics: ComparisonRepoMetrics) => metrics.default_branch],
                    ['Top imports', (metrics: ComparisonRepoMetrics) => metrics.top_imports?.join(', ')],
                    ['Top directories', (metrics: ComparisonRepoMetrics) =>
                      Object.entries(metrics.top_directories ?? {}).map(([path, count]) => `${path} (${count})`).join(', ')],
                  ] as const).map(([label, format]) => (
                    <tr key={label}>
                      <th scope="row" className="px-3 py-1.5 text-surface-500 font-normal">{label}</th>
                      <td className="px-3 py-1.5">{format(metricsA) || '—'}</td>
                      <td className="px-3 py-1.5">{format(metricsB) || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {structuredResult?.overview && <p>{renderNarrative(structuredResult.overview)}</p>}
          {structuredResult && structuredResult.axes?.length > 0 && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {structuredResult.axes.map((ax) => (
                <div
                  key={`axis-${ax.dimension}`}
                  className="rounded border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900 p-3 text-xs space-y-1.5"
                >
                  <div className="font-semibold text-surface-800 dark:text-surface-100 uppercase tracking-wide text-[11px]">
                    {ax.dimension.replace('_', ' ')}
                  </div>
                  <p className="text-surface-600 dark:text-surface-300 whitespace-pre-wrap">{renderNarrative(ax.summary)}</p>
                  <div className="comparison-sides">
                    {([['A', ax.repo_a_highlights, ax.cited_sources_a], ['B', ax.repo_b_highlights, ax.cited_sources_b]] as const).map(([side, highlights, citations]) => (
                      <div key={side}>
                        <strong>Repository {side}</strong>
                        {highlights.map((item, index) => <p key={index}>{renderNarrative(item)}</p>)}
                        {citations.map((item, index) => <p key={index}>{renderNarrative(item)}</p>)}
                      </div>
                    ))}
                  </div>
                  {ax.key_differences.map((item, index) => <p key={index}>{renderNarrative(item)}</p>)}
                </div>
              ))}
            </div>
          )}
          {structuredResult && ([
            ['Similarities', structuredResult.similarities],
            ['Differences', structuredResult.differences],
            ['Trade-offs', structuredResult.tradeoffs],
          ] as const).map(([title, items]) => items?.length > 0 && (
            <section key={title}>
              <h3 className="font-semibold">{title}</h3>
              <ul className="list-disc pl-5">
                {items.map((item, index) => <li key={index}>{renderNarrative(item)}</li>)}
              </ul>
            </section>
          ))}

          {narrative && (
            <div className="rounded-md bg-white dark:bg-surface-900 border border-surface-200 dark:border-surface-700 p-3 text-sm text-surface-800 dark:text-surface-100 whitespace-pre-wrap">
              {renderNarrative(narrative)}
            </div>
          )}

          {!abstained && (citedA.length > 0 || citedB.length > 0) && (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              <div>
                <div className="text-xs font-semibold text-green-700 dark:text-green-400 mb-1 inline-flex items-center gap-1">
                  <CheckCircle2 className="w-3.5 h-3.5" /> Verified Repo A Citations ({citedA.length})
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {citedA.map((src) => renderCitation(src, src.rank))}
                  {citedA.length === 0 && <span className="text-xs text-surface-400">None cited</span>}
                </div>
              </div>
              <div>
                <div className="text-xs font-semibold text-green-700 dark:text-green-400 mb-1 inline-flex items-center gap-1">
                  <CheckCircle2 className="w-3.5 h-3.5" /> Verified Repo B Citations ({citedB.length})
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {citedB.map((src) => renderCitation(src, src.rank))}
                  {citedB.length === 0 && <span className="text-xs text-surface-400">None cited</span>}
                </div>
              </div>
            </div>
          )}

          {rejectedCitations.length > 0 && (
            <div className="text-xs text-amber-700">
              Rejected / unverified citations: {rejectedCitations.join(', ')}
            </div>
          )}

          {(sourcesA.length > 0 || sourcesB.length > 0) && (
            <div className="space-y-1.5">
              <div className="text-xs font-semibold text-surface-500">
                Retrieved Evidence & Provenance (A: {sourcesA.length} · B: {sourcesB.length})
              </div>
              <div className="space-y-1.5">
                {sources.map((src) => {
                  const k = `${src.repository_side}-${src.rank}-${src.file_path}-${src.start_line}-${src.end_line}`
                  const isOpen = expandedSnippetKey === k
                  return (
                    <div
                      key={k}
                      className="rounded border border-surface-200 dark:border-surface-700 bg-white dark:bg-surface-900 p-2 text-xs"
                    >
                      <div className="w-full flex flex-wrap items-center justify-between gap-2 text-left">
                        <button
                          type="button"
                          onClick={() => setExpandedSnippetKey(isOpen ? null : k)}
                          className="font-mono text-surface-800 dark:text-surface-200 comparison-citation-link"
                          aria-expanded={isOpen}
                        >
                          [{src.repository_side}:{src.file_path}:{src.start_line}-{src.end_line}]
                          {src.symbol_name ? ` (${src.symbol_name})` : ''}
                        </button>
                        <span
                          className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                            src.included_in_prompt === true
                              ? 'bg-blue-50 text-blue-700'
                              : 'bg-surface-100 text-surface-600'
                          }`}
                        >
                          {src.included_in_prompt === true ? 'included in prompt' : src.included_in_prompt === false ? 'excluded by budget' : 'prompt inclusion unknown'}
                        </span>
                      </div>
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

      {/* Saved Comparison History */}
      <div className="border-t border-surface-200 dark:border-surface-800 pt-4">
        <div className="flex items-center justify-between mb-2">
          <div className="inline-flex items-center gap-1.5 text-xs font-semibold text-surface-600 dark:text-surface-300">
            <History className="w-3.5 h-3.5" /> Saved Comparisons
          </div>
          {historyLoading && <span role="status" className="text-xs text-surface-400">Loading history...</span>}
          {detailLoading && <span className="text-xs text-surface-400">Loading comparison details...</span>}
        </div>

        {historyError && <div role="alert" className="text-xs text-red-600 mb-2">{historyError}</div>}
        <button type="button" className="comparison-citation-link" disabled={historyLoading || streaming} onClick={loadHistory}>Refresh history</button>

        {!historyLoading && !historyError && history.length === 0 && (
          <div className="text-xs text-surface-400">
            No saved repository comparisons yet.
          </div>
        )}

        <ul className="space-y-1.5">
          {history.map((item) => (
            <li
              key={item.id}
              className={`comparison-history-row flex items-center justify-between gap-2 rounded border px-2.5 py-1.5 text-xs ${
                activeComparisonId === item.id
                  ? 'border-brand-500 bg-brand-50/40 dark:bg-brand-900/20'
                  : 'border-surface-200 dark:border-surface-700'
              }`}
            >
              <button
                type="button"
                disabled={streaming}
                onClick={() => void handleLoadComparison(item.id)}
                className="flex-1 text-left truncate text-surface-800 dark:text-surface-200"
              >
                <span className="font-semibold text-brand-700 dark:text-brand-400 mr-1.5">
                  [{item.repository_a_full_name} vs {item.repository_b_full_name}]
                </span>
                {item.query}
              </button>
              <span className="font-mono text-[11px] text-surface-400 shrink-0">
                {item.status} · {item.grounding_status}
              </span>
              <button
                type="button"
                disabled={streaming || detailLoading || item.status === 'running'}
                aria-label={`Delete comparison ${item.repository_a_full_name} vs ${item.repository_b_full_name}`}
                onClick={() => void handleDeleteComparison(item.id)}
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

export default ComparisonPanel

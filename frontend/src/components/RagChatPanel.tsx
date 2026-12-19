import React, { useState, useEffect, useCallback, useRef } from 'react'
import {
  MessageSquare,
  Send,
  RotateCcw,
  Sparkles,
  FileCode2,
  AlertCircle,
  History,
  Trash2,
  CheckCircle2,
  ShieldAlert,
} from 'lucide-react'
import Button from '@/components/ui/Button'
import { CodePreview } from '../code/CodePreview'
import '../code/code.css'
import './chat.css'
import { authFetch } from '@/utils/authFetch'

interface RepositorySummary {
  id: string
  full_name: string
  status: string
  embedding_status: string
  embedded_units_count: number
}

interface SourceReference {
  id?: string
  code_unit_id?: string
  rank: number
  file_path: string
  language?: string
  unit_type?: string
  symbol_name?: string
  start_line: number
  end_line: number
  similarity_score: number
  snippet?: string
  cited_in_answer: boolean
  included_in_prompt?: boolean | null
}

interface ChatTurn {
  id: string
  role: 'user' | 'assistant'
  content: string
  model_name?: string | null
  latency_ms?: number
  grounded?: boolean
  abstained?: boolean
  rejected_citations?: string[]
  interrupted?: boolean
  sources?: SourceReference[]
}

interface ConversationSummary {
  id: string
  repository_id?: string | null
  repository_full_name?: string | null
  title: string
  model_name: string
  embedding_model?: string | null
  message_count: number
  created_at: string
  updated_at: string
}

interface ConversationMessagePayload {
  id: string
  role: 'user' | 'assistant'
  content: string
  model_name?: string | null
  retrieved_chunks_count: number
  latency_ms?: number
  sources: SourceReference[]
}

interface ConversationDetailPayload extends ConversationSummary {
  messages: ConversationMessagePayload[]
}

const isAbortError = (err: unknown): boolean =>
  typeof err === 'object' && err !== null && (err as { name?: string }).name === 'AbortError'

export const RagChatPanel: React.FC<{
  initialRepoId?: string | null
  lockRepository?: boolean
  onSource?: (repoId: string, source: SourceReference) => void
}> = ({ initialRepoId = null, lockRepository = false, onSource }) => {
  const transcriptRef = useRef<HTMLDivElement>(null)
  const followRef = useRef(true)
  const preferredRepoRef = useRef(initialRepoId)
  const [repos, setRepos] = useState<RepositorySummary[]>([])
  const [selectedRepoId, setSelectedRepoId] = useState<string>('')
  const [question, setQuestion] = useState('')
  const [conversationId, setConversationId] = useState<string | null>(null)
  const [turns, setTurns] = useState<ChatTurn[]>([])
  const [streaming, setStreaming] = useState(false)
  useEffect(() => {
    const el = transcriptRef.current
    if (el && followRef.current) el.scrollTop = el.scrollHeight
  }, [turns])
  const [syncingByRepo, setSyncingByRepo] = useState<Record<string, boolean>>({})
  const [error, setError] = useState<string | null>(null)
  const [expandedSnippetKey, setExpandedSnippetKey] = useState<string | null>(null)

  // Saved conversation history state scoped strictly to `selectedRepoId`
  const [conversations, setConversations] = useState<ConversationSummary[]>([])
  const [conversationsLoading, setConversationsLoading] = useState(false)
  const [conversationDetailLoading, setConversationDetailLoading] = useState(false)
  const [historyError, setHistoryError] = useState<string | null>(null)

  // Operation-specific refs isolate list, detail, stream, repo-refresh, sync, and delete races independently
  const activeRepoIdRef = useRef<string>('')
  const conversationIdRef = useRef<string | null>(null)
  const streamAbortRef = useRef<AbortController | null>(null)
  const streamReaderRef = useRef<ReadableStreamDefaultReader<Uint8Array> | null>(null)
  const listAbortRef = useRef<AbortController | null>(null)
  const detailAbortRef = useRef<AbortController | null>(null)
  const reposAbortRef = useRef<AbortController | null>(null)
  const listSeqRef = useRef(0)
  const detailSeqRef = useRef(0)
  const streamSeqRef = useRef(0)
  const reposSeqRef = useRef(0)
  const syncOpSeqRef = useRef(0)
  const activeSyncOpByRepoRef = useRef<Record<string, number>>({})
  const deleteOpSeqRef = useRef(0)
  const isMountedRef = useRef(true)

  useEffect(() => {
    conversationIdRef.current = conversationId
  }, [conversationId])

  useEffect(() => {
    isMountedRef.current = true
    return () => {
      isMountedRef.current = false
      streamAbortRef.current?.abort()
      const readerOnUnmount = streamReaderRef.current
      if (readerOnUnmount && typeof readerOnUnmount.cancel === 'function') {
        void readerOnUnmount.cancel().catch(() => {})
      }
      listAbortRef.current?.abort()
      detailAbortRef.current?.abort()
      reposAbortRef.current?.abort()
    }
  }, [])

  // Cancels view-bound async requests when switching repos without disturbing per-repo sync ownership
  const invalidateRepoViewOperations = useCallback(() => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null
    const activeReader = streamReaderRef.current
    if (activeReader && typeof activeReader.cancel === 'function') {
      void activeReader.cancel().catch(() => {})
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

  const loadRepos = useCallback(async () => {
    reposAbortRef.current?.abort()
    const controller = new AbortController()
    reposAbortRef.current = controller
    const reqSeq = ++reposSeqRef.current
    try {
      const resp = await authFetch('/api/v1/repositories', { signal: controller.signal })
      if (!isMountedRef.current || reposSeqRef.current !== reqSeq) return
      if (!resp.ok) throw new Error('Repositories unavailable. Use Refresh Repos to retry.')
      const data: RepositorySummary[] = await resp.json()
      if (!isMountedRef.current || reposSeqRef.current !== reqSeq) return
      setRepos(data)
      if (lockRepository) {
        const id = data.find((r) => r.id === initialRepoId)?.id ?? ''
        activeRepoIdRef.current = id
        setSelectedRepoId(id)
        return
      }
      setSelectedRepoId((current) => {
        if (current && data.some((r) => r.id === current)) {
          activeRepoIdRef.current = current
          return current
        }
        if (data.length === 0) {
          activeRepoIdRef.current = ''
          return ''
        }
        const preferred =
          data.find((r) => r.id === preferredRepoRef.current) ||
          data.find((r) => r.status === 'ready' && r.embedding_status === 'ready') ||
          data.find((r) => r.status === 'ready') ||
          data[0]
        activeRepoIdRef.current = preferred.id
        return preferred.id
      })
    } catch (err) {
      if (isAbortError(err)) return
      if (isMountedRef.current && reposSeqRef.current === reqSeq)
        setError('Repositories unavailable. Use Refresh Repos to retry.')
    } finally {
      if (reposAbortRef.current === controller) {
        reposAbortRef.current = null
      }
    }
  }, [initialRepoId, lockRepository])

  const loadConversations = useCallback(async (repoId: string) => {
    listAbortRef.current?.abort()
    listAbortRef.current = null
    const requestSeq = ++listSeqRef.current

    if (!isMountedRef.current) return
    if (!repoId) {
      setConversations([])
      setHistoryError(null)
      setConversationsLoading(false)
      return
    }

    const controller = new AbortController()
    listAbortRef.current = controller
    setConversationsLoading(true)
    setHistoryError(null)
    try {
      const resp = await authFetch(
        `/api/v1/chat/conversations?repository_id=${encodeURIComponent(repoId)}`,
        { signal: controller.signal },
      )
      if (
        !isMountedRef.current ||
        listSeqRef.current !== requestSeq ||
        activeRepoIdRef.current !== repoId
      ) {
        return
      }
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}))
        throw new Error(body.detail || `Failed to load conversation history (${resp.status})`)
      }
      const data: ConversationSummary[] = await resp.json()
      if (
        !isMountedRef.current ||
        listSeqRef.current !== requestSeq ||
        activeRepoIdRef.current !== repoId
      ) {
        return
      }
      // Enforce strict client-side repo scoping alongside server filter
      setConversations(data.filter((c) => c.repository_id === repoId))
    } catch (err) {
      if (isAbortError(err)) return
      if (
        !isMountedRef.current ||
        listSeqRef.current !== requestSeq ||
        activeRepoIdRef.current !== repoId
      ) {
        return
      }
      setConversations([])
      setHistoryError(err instanceof Error ? err.message : String(err))
    } finally {
      if (listAbortRef.current === controller) {
        listAbortRef.current = null
      }
      if (isMountedRef.current && listSeqRef.current === requestSeq) {
        setConversationsLoading(false)
      }
    }
  }, [])

  useEffect(() => {
    loadRepos()
  }, [loadRepos])

  // Clear active chat state & reload saved conversations whenever selected repository changes
  useEffect(() => {
    activeRepoIdRef.current = selectedRepoId
    conversationIdRef.current = null
    invalidateRepoViewOperations()
    setStreaming(false)
    setConversationDetailLoading(false)
    setConversationId(null)
    setTurns([])
    setConversations([])
    setError(null)
    setHistoryError(null)
    setExpandedSnippetKey(null)
    loadConversations(selectedRepoId)
  }, [selectedRepoId, invalidateRepoViewOperations, loadConversations])

  const handleRepositoryChange = (nextRepoId: string) => {
    if (nextRepoId === activeRepoIdRef.current) return
    activeRepoIdRef.current = nextRepoId
    conversationIdRef.current = null
    invalidateRepoViewOperations()
    setSelectedRepoId(nextRepoId)
  }

  const selectedRepo = repos.find((r) => r.id === selectedRepoId) || null
  const syncingEmbeddings = Boolean(selectedRepoId && syncingByRepo[selectedRepoId])

  const handleSyncEmbeddings = async () => {
    const targetRepoId = activeRepoIdRef.current
    if (!targetRepoId) return

    const syncOpId = ++syncOpSeqRef.current
    activeSyncOpByRepoRef.current[targetRepoId] = syncOpId
    setSyncingByRepo((prev) => ({ ...prev, [targetRepoId]: true }))
    setError(null)
    try {
      const resp = await authFetch(`/api/v1/repositories/${targetRepoId}/embeddings`, {
        method: 'POST',
      })
      const isSameActiveRepo = activeRepoIdRef.current === targetRepoId
      const isLatestRepoSync = activeSyncOpByRepoRef.current[targetRepoId] === syncOpId
      if (!isMountedRef.current || !isLatestRepoSync || !isSameActiveRepo) {
        return
      }
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}))
        throw new Error(body.detail || `Embedding sync failed (${resp.status})`)
      }
      await loadRepos()
    } catch (err) {
      if (
        isMountedRef.current &&
        activeSyncOpByRepoRef.current[targetRepoId] === syncOpId &&
        activeRepoIdRef.current === targetRepoId
      ) {
        setError(err instanceof Error ? err.message : String(err))
      }
    } finally {
      if (activeSyncOpByRepoRef.current[targetRepoId] === syncOpId) {
        delete activeSyncOpByRepoRef.current[targetRepoId]
        if (isMountedRef.current) {
          setSyncingByRepo((prev) => {
            if (!prev[targetRepoId]) return prev
            const next = { ...prev }
            delete next[targetRepoId]
            return next
          })
        }
      }
    }
  }

  const handleResetConversation = () => {
    streamAbortRef.current?.abort()
    streamAbortRef.current = null
    const activeReader = streamReaderRef.current
    if (activeReader && typeof activeReader.cancel === 'function') {
      void activeReader.cancel().catch(() => {})
    }
    streamReaderRef.current = null
    detailAbortRef.current?.abort()
    detailAbortRef.current = null
    detailSeqRef.current += 1
    streamSeqRef.current += 1
    conversationIdRef.current = null
    setStreaming(false)
    setConversationDetailLoading(false)
    setConversationId(null)
    setTurns([])
    setError(null)
    setExpandedSnippetKey(null)
  }

  const handleSelectConversation = async (targetConvId: string) => {
    const targetRepoId = activeRepoIdRef.current
    if (!targetConvId || !targetRepoId || streaming) return

    detailAbortRef.current?.abort()
    const controller = new AbortController()
    detailAbortRef.current = controller
    const detailSeq = ++detailSeqRef.current

    setConversationDetailLoading(true)
    setHistoryError(null)
    setError(null)
    setExpandedSnippetKey(null)
    try {
      const resp = await authFetch(
        `/api/v1/chat/conversations/${encodeURIComponent(targetConvId)}`,
        {
          signal: controller.signal,
        },
      )
      if (
        !isMountedRef.current ||
        detailSeqRef.current !== detailSeq ||
        activeRepoIdRef.current !== targetRepoId
      ) {
        return
      }
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}))
        throw new Error(body.detail || `Failed to open conversation (${resp.status})`)
      }
      const detail: ConversationDetailPayload = await resp.json()
      if (
        !isMountedRef.current ||
        detailSeqRef.current !== detailSeq ||
        activeRepoIdRef.current !== targetRepoId
      ) {
        return
      }
      if (detail.repository_id !== activeRepoIdRef.current) {
        throw new Error('Selected conversation does not belong to the active repository.')
      }
      conversationIdRef.current = detail.id
      setConversationId(detail.id)
      setTurns(
        detail.messages.map((m) => ({
          id: m.id,
          role: m.role,
          content: m.content,
          model_name: m.model_name,
          latency_ms: m.latency_ms,
          grounded: undefined,
          abstained: false,
          sources: m.sources || [],
        })),
      )
    } catch (err) {
      if (isAbortError(err)) return
      if (
        !isMountedRef.current ||
        detailSeqRef.current !== detailSeq ||
        activeRepoIdRef.current !== targetRepoId
      ) {
        return
      }
      setHistoryError(err instanceof Error ? err.message : String(err))
    } finally {
      if (detailAbortRef.current === controller) {
        detailAbortRef.current = null
      }
      if (isMountedRef.current && detailSeqRef.current === detailSeq) {
        setConversationDetailLoading(false)
      }
    }
  }

  const handleDeleteConversation = async (targetConvId: string, e: React.MouseEvent) => {
    e.stopPropagation()
    const targetRepoId = activeRepoIdRef.current
    if (!targetRepoId) return

    const deleteOpId = ++deleteOpSeqRef.current
    setHistoryError(null)
    try {
      const resp = await authFetch(
        `/api/v1/chat/conversations/${encodeURIComponent(targetConvId)}`,
        {
          method: 'DELETE',
        },
      )
      if (!isMountedRef.current || activeRepoIdRef.current !== targetRepoId) {
        return
      }
      if (!resp.ok && resp.status !== 204) {
        const body = await resp.json().catch(() => ({}))
        throw new Error(body.detail || `Failed to delete conversation (${resp.status})`)
      }
      if (conversationIdRef.current === targetConvId) {
        handleResetConversation()
      }
      await loadConversations(targetRepoId)
    } catch (err) {
      if (
        !isMountedRef.current ||
        activeRepoIdRef.current !== targetRepoId ||
        deleteOpSeqRef.current !== deleteOpId
      ) {
        return
      }
      setHistoryError(err instanceof Error ? err.message : String(err))
    }
  }

  const handleAsk = async (e: React.FormEvent) => {
    e.preventDefault()
    const trimmed = question.trim()
    const targetRepoId = activeRepoIdRef.current
    if (!trimmed || !targetRepoId || streaming || streamAbortRef.current) return

    detailAbortRef.current?.abort()
    detailAbortRef.current = null
    detailSeqRef.current += 1
    setConversationDetailLoading(false)

    const streamSeq = ++streamSeqRef.current
    const initialConvId = conversationIdRef.current
    setError(null)
    setStreaming(true)
    setQuestion('')

    followRef.current = true
    const userTurnId = `user-${Date.now()}-${streamSeq}`
    const assistantTurnId = `assistant-${Date.now()}-${streamSeq}`

    setTurns((prev) => [
      ...prev,
      { id: userTurnId, role: 'user', content: trimmed },
      { id: assistantTurnId, role: 'assistant', content: '', sources: [] },
    ])

    const controller = new AbortController()
    streamAbortRef.current = controller

    const isStillCurrentStream = (): boolean =>
      isMountedRef.current &&
      streamSeqRef.current === streamSeq &&
      activeRepoIdRef.current === targetRepoId

    try {
      const resp = await authFetch('/api/v1/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          repository_id: targetRepoId,
          query: trimmed,
          conversation_id: initialConvId,
        }),
        signal: controller.signal,
      })

      if (!isStillCurrentStream()) return

      if (!resp.ok) {
        const errPayload = await resp.json().catch(() => ({}))
        throw new Error(errPayload.detail || `Request failed (${resp.status})`)
      }
      if (!resp.body) {
        throw new Error('Streaming response body unavailable.')
      }

      const reader = resp.body.getReader()
      streamReaderRef.current = reader
      const decoder = new TextDecoder()
      let buffer = ''
      let completed = false

      const applyEvent = (rawEvent: string) => {
        if (!isStillCurrentStream()) return
        const lines = rawEvent.split('\n')
        let eventName = 'message'
        let dataLine = ''
        for (const line of lines) {
          if (line.startsWith('event:')) {
            eventName = line.slice(6).trim()
          } else if (line.startsWith('data:')) {
            dataLine += line.slice(5).trim()
          }
        }
        if (!dataLine) return
        const payload = JSON.parse(dataLine)

        if (!isStillCurrentStream()) return

        if (eventName === 'metadata') {
          setTurns((prev) =>
            prev.map((t) =>
              t.id === assistantTurnId
                ? {
                    ...t,
                    model_name: payload.model_name,
                    grounded: payload.grounded,
                    abstained: payload.abstained,
                    sources: payload.sources || [],
                  }
                : t,
            ),
          )
        } else if (eventName === 'token') {
          setTurns((prev) =>
            prev.map((t) =>
              t.id === assistantTurnId ? { ...t, content: t.content + (payload.token || '') } : t,
            ),
          )
        } else if (eventName === 'done') {
          completed = true
          const isAbstained = Boolean(payload.abstained || payload.grounded === false)
          if (!isAbstained && payload.conversation_id) {
            conversationIdRef.current = payload.conversation_id
            setConversationId(payload.conversation_id)
          }
          setTurns((prev) =>
            prev.map((t) =>
              t.id === assistantTurnId
                ? {
                    ...t,
                    content: payload.answer || t.content,
                    model_name: payload.model_name,
                    latency_ms: payload.latency_ms,
                    grounded:
                      payload.grounded === true
                        ? true
                        : payload.grounded === false
                          ? false
                          : undefined,
                    abstained: isAbstained,
                    rejected_citations: payload.rejected_citations || [],
                    sources: payload.sources || t.sources || [],
                  }
                : t,
            ),
          )
          if (!isAbstained) {
            loadConversations(targetRepoId)
          }
        } else if (eventName === 'error') {
          throw new Error(payload.detail || 'Streaming generation error.')
        }
      }

      while (true) {
        const { done, value } = await reader.read()
        if (!isStillCurrentStream()) {
          if (typeof reader.cancel === 'function') {
            await reader.cancel().catch(() => {})
          }
          return
        }
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        buffer = buffer.replace(/\r\n/g, '\n')
        let boundary = buffer.indexOf('\n\n')
        while (boundary !== -1) {
          const frame = buffer.slice(0, boundary).trim()
          buffer = buffer.slice(boundary + 2)
          if (frame) applyEvent(frame)
          boundary = buffer.indexOf('\n\n')
        }
      }
      buffer += decoder.decode()
      const trailing = buffer.trim()
      if (trailing) {
        applyEvent(trailing)
      }
      if (!completed && isStillCurrentStream())
        throw new Error(
          'Response interrupted before completion. Review saved history before retrying.',
        )
    } catch (err) {
      if (!isAbortError(err) && isStillCurrentStream()) {
        const message = err instanceof Error ? err.message : String(err)
        setError(message)
        setQuestion(trimmed)
        setTurns((prev) =>
          prev.map((t) => (t.id === assistantTurnId ? { ...t, interrupted: true } : t)),
        )
        setTurns((prev) => prev.filter((t) => t.id !== assistantTurnId || t.content.length > 0))
      }
    } finally {
      if (streamAbortRef.current === controller) {
        streamAbortRef.current = null
      }
      if (streamSeqRef.current === streamSeq) streamReaderRef.current = null
      if (isMountedRef.current && streamSeqRef.current === streamSeq) {
        setStreaming(false)
      }
    }
  }

  return (
    <section className="rag-chat rounded-xl border border-surface-200 dark:border-surface-800 bg-white dark:bg-surface-900 p-6 shadow-sm space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-surface-200 dark:border-surface-800 pb-4">
        <div className="flex items-center gap-2.5">
          <div className="w-8 h-8 rounded-lg bg-brand-100 dark:bg-brand-950 flex items-center justify-center">
            <MessageSquare className="w-4 h-4 text-brand-600 dark:text-brand-400" />
          </div>
          <div>
            <h3 className="text-md font-semibold text-surface-900 dark:text-surface-50">
              Codebase conversation
            </h3>
            <p className="text-xs text-surface-400">
              Ask about this repository and inspect the source behind each answer.
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <Button
            type="button"
            variant="outline"
            onClick={loadRepos}
            className="text-xs py-1.5 px-3"
          >
            Refresh Repos
          </Button>
          {(turns.length > 0 || conversationId) && (
            <Button
              type="button"
              variant="secondary"
              onClick={handleResetConversation}
              className="text-xs py-1.5 px-3 gap-1.5"
            >
              <RotateCcw className="w-3.5 h-3.5" />
              New Chat
            </Button>
          )}
        </div>
      </div>

      {/* Repository selector + embedding sync quick trigger */}
      <div className="flex flex-wrap items-center gap-3">
        <label
          htmlFor="rag-repo-select"
          className="text-xs font-medium text-surface-600 dark:text-surface-300"
        >
          Target Repository:
        </label>
        <select
          id="rag-repo-select"
          value={selectedRepoId}
          disabled={lockRepository}
          onChange={(e) => handleRepositoryChange(e.target.value)}
          className="flex-1 min-w-[220px] rounded-lg border border-surface-300 dark:border-surface-700 bg-surface-50 dark:bg-surface-950 px-3 py-1.5 text-sm text-surface-900 dark:text-surface-100"
        >
          {!selectedRepoId ? (
            <option value="">{lockRepository ? 'Repository unavailable' : 'No repositories connected yet'}</option>
          ) : (
            repos.map((r) => (
              <option key={r.id} value={r.id}>
                {r.full_name} ({r.status} · embeddings: {r.embedding_status},{' '}
                {r.embedded_units_count} units)
              </option>
            ))
          )}
        </select>

        {selectedRepo &&
          selectedRepo.status === 'ready' &&
          selectedRepo.embedding_status !== 'ready' && (
            <Button
              type="button"
              variant="outline"
              onClick={handleSyncEmbeddings}
              disabled={syncingEmbeddings}
              className="text-xs py-1.5 px-3 gap-1.5"
            >
              <Sparkles className="w-3.5 h-3.5" />
              {syncingEmbeddings ? 'Embedding...' : 'Generate Embeddings'}
            </Button>
          )}
      </div>

      {/* Saved conversations list scoped to the active repository */}
      {selectedRepoId && (
        <div className="rounded-lg border border-surface-200 dark:border-surface-800 bg-surface-50 dark:bg-surface-950 p-3 space-y-2">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-xs font-medium text-surface-700 dark:text-surface-200">
              <History className="w-3.5 h-3.5 text-surface-400" />
              <span>Saved Conversations ({conversations.length})</span>
            </div>
            <button
              type="button"
              onClick={() => loadConversations(activeRepoIdRef.current)}
              disabled={conversationsLoading}
              className="text-[11px] text-brand-600 dark:text-brand-400 hover:underline"
            >
              {conversationsLoading ? 'Loading...' : 'Refresh History'}
            </button>
          </div>

          {historyError && (
            <div className="rounded-md border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 px-2.5 py-1.5 text-xs text-red-700 dark:text-red-300 flex items-center gap-1.5">
              <AlertCircle className="w-3.5 h-3.5 shrink-0" />
              <span>{historyError}</span>
            </div>
          )}

          {conversationsLoading ? (
            <p className="text-xs text-surface-400 italic">Loading saved conversations...</p>
          ) : conversations.length === 0 ? (
            <p className="text-xs text-surface-400 italic">
              No saved conversations for this repository yet.
            </p>
          ) : (
            <div className="flex flex-wrap gap-1.5 max-h-32 overflow-y-auto">
              {conversations.map((conv) => {
                const isActive = conversationId === conv.id
                return (
                  <div
                    key={conv.id}
                    role="button"
                    tabIndex={0}
                    data-conversation-id={conv.id}
                    onClick={() => handleSelectConversation(conv.id)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        handleSelectConversation(conv.id)
                      }
                    }}
                    className={`group inline-flex items-center gap-2 rounded-md border px-2.5 py-1 text-xs cursor-pointer transition-colors ${
                      isActive
                        ? 'border-brand-500 bg-brand-50 dark:bg-brand-950/40 text-brand-700 dark:text-brand-300'
                        : 'border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-900 text-surface-700 dark:text-surface-200 hover:border-brand-300'
                    }`}
                  >
                    <span className="truncate max-w-[220px]" title={conv.title}>
                      {conv.title}
                    </span>
                    <span className="text-[10px] opacity-65 font-mono">({conv.message_count})</span>
                    <button
                      type="button"
                      onClick={(e) => handleDeleteConversation(conv.id, e)}
                      aria-label={`Delete conversation ${conv.title}`}
                      className="text-surface-400 hover:text-red-500 transition-colors"
                    >
                      <Trash2 className="w-3 h-3" />
                    </button>
                  </div>
                )
              })}
            </div>
          )}

          {conversationDetailLoading && (
            <p className="text-xs text-surface-400 animate-pulse">
              Loading selected conversation messages...
            </p>
          )}
        </div>
      )}

      {error && (
        <div className="rounded-lg border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 p-3 text-xs text-red-700 dark:text-red-300 flex items-center gap-2">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{error}</span>
        </div>
      )}

      {/* Conversation turns */}
      {turns.length > 0 && (
        <div
          ref={transcriptRef}
          onScroll={(e) => {
            const el = e.currentTarget
            followRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 70
          }}
          className="chat-transcript space-y-4 max-h-[520px] overflow-y-auto pr-1"
        >
          {turns.map((turn) => {
            const citedSources = (turn.sources || []).filter((s) => s.cited_in_answer)
            const uncitedSources = (turn.sources || []).filter((s) => !s.cited_in_answer)
            const isAbstainedTurn = turn.abstained === true || turn.grounded === false

            return (
              <div
                key={turn.id}
                data-role={turn.role}
                className={`rounded-lg p-4 text-sm ${
                  turn.role === 'user'
                    ? 'bg-brand-50 dark:bg-brand-950/30 border border-brand-200 dark:border-brand-900/50 ml-8'
                    : isAbstainedTurn
                      ? 'bg-amber-50 dark:bg-amber-950/20 border border-amber-300 dark:border-amber-800 mr-4 space-y-2'
                      : 'bg-surface-50 dark:bg-surface-950 border border-surface-200 dark:border-surface-800 mr-4 space-y-3'
                }`}
              >
                <div className="flex items-center justify-between text-[11px] text-surface-400 mb-1">
                  <span className="font-semibold uppercase tracking-wide flex items-center gap-1.5">
                    {turn.role === 'user' ? (
                      'You'
                    ) : isAbstainedTurn ? (
                      <span className="inline-flex items-center gap-1 text-amber-700 dark:text-amber-300">
                        <ShieldAlert className="w-3.5 h-3.5" />
                        No Code Evidence Found (Abstained · Not Persisted)
                      </span>
                    ) : (
                      `RepoMind (${turn.model_name || 'Ollama'})`
                    )}
                  </span>
                  {turn.latency_ms !== undefined && (
                    <span className="font-mono">{(turn.latency_ms / 1000).toFixed(2)}s</span>
                  )}
                </div>

                <div className="whitespace-pre-wrap text-surface-800 dark:text-surface-100 leading-relaxed">
                  <ResponseText
                    content={
                      turn.content || (streaming && turn.role === 'assistant' ? 'Thinking...' : '')
                    }
                  />
                  {turn.interrupted && (
                    <p role="status">Response interrupted. Partial text may be incomplete.</p>
                  )}
                  {turn.role === 'assistant' && turn.grounded === undefined && (
                    <small>Grounding status not recorded.</small>
                  )}
                </div>

                {turn.rejected_citations && turn.rejected_citations.length > 0 && (
                  <div className="text-[11px] text-amber-700 dark:text-amber-300 font-mono">
                    Ignored unverified/malformed model citations:{' '}
                    {turn.rejected_citations.join(', ')}
                  </div>
                )}

                {turn.sources && turn.sources.length > 0 && (
                  <div className="pt-2 border-t border-surface-200 dark:border-surface-800 space-y-2">
                    {citedSources.length > 0 && (
                      <div className="space-y-1.5" data-testid="validated-citations-section">
                        <span className="text-[11px] font-medium text-green-700 dark:text-green-400 inline-flex items-center gap-1">
                          <CheckCircle2 className="w-3.5 h-3.5" />
                          Validated Answer Citations ({citedSources.length}):
                        </span>
                        <div className="flex flex-wrap gap-1.5">
                          {citedSources.map((src) => {
                            const key = `${turn.id}-${src.rank}-${src.file_path}`
                            const isExpanded = expandedSnippetKey === key
                            return (
                              <button
                                key={key}
                                type="button"
                                onClick={() => setExpandedSnippetKey(isExpanded ? null : key)}
                                className="inline-flex items-center gap-1 rounded-md border border-green-400 dark:border-green-700 bg-green-50 dark:bg-green-950/40 px-2 py-1 text-[11px] font-mono text-green-800 dark:text-green-200 transition-colors"
                              >
                                <FileCode2 className="w-3 h-3" />
                                <span>
                                  {src.file_path}:{src.start_line}-{src.end_line}
                                </span>
                                <span className="opacity-70">
                                  ({src.similarity_score.toFixed(2)})
                                </span>
                                {src.included_in_prompt === true && (
                                  <span className="ml-1 rounded bg-green-200/70 dark:bg-green-900/60 px-1 text-[10px]">
                                    prompt-included
                                  </span>
                                )}
                              </button>
                            )
                          })}
                        </div>
                      </div>
                    )}

                    {uncitedSources.length > 0 && (
                      <div className="space-y-1.5" data-testid="retrieved-context-section">
                        <span className="text-[11px] font-medium text-surface-500">
                          Retrieved Context (not directly cited in answer: {uncitedSources.length}):
                        </span>
                        <div className="flex flex-wrap gap-1.5">
                          {uncitedSources.map((src) => {
                            const key = `${turn.id}-${src.rank}-${src.file_path}`
                            const isExpanded = expandedSnippetKey === key
                            return (
                              <button
                                key={key}
                                type="button"
                                onClick={() => setExpandedSnippetKey(isExpanded ? null : key)}
                                className="inline-flex items-center gap-1 rounded-md border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-900 px-2 py-1 text-[11px] font-mono text-surface-600 dark:text-surface-300 transition-colors"
                              >
                                <FileCode2 className="w-3 h-3" />
                                <span>
                                  {src.file_path}:{src.start_line}-{src.end_line}
                                </span>
                                <span className="opacity-65">
                                  ({src.similarity_score.toFixed(2)})
                                </span>
                                {src.included_in_prompt === true ? (
                                  <span className="ml-1 rounded bg-surface-100 dark:bg-surface-800 px-1 text-[10px] opacity-80">
                                    included in prompt
                                  </span>
                                ) : src.included_in_prompt === false ? (
                                  <span className="ml-1 rounded bg-amber-100 dark:bg-amber-950/50 text-amber-800 dark:text-amber-200 px-1 text-[10px]">
                                    excluded by prompt budget
                                  </span>
                                ) : (
                                  <span className="ml-1 rounded bg-surface-100 dark:bg-surface-800 px-1 text-[10px] opacity-70">
                                    prompt provenance unrecorded
                                  </span>
                                )}
                              </button>
                            )
                          })}
                        </div>
                      </div>
                    )}

                    {turn.sources.map((src) => {
                      const key = `${turn.id}-${src.rank}-${src.file_path}`
                      if (expandedSnippetKey !== key) return null
                      return (
                        <div key={`${key}-pre`}>
                          {onSource && (
                            <button
                              type="button"
                              className="open-source"
                              onClick={() => onSource(selectedRepoId, src)}
                            >
                              Open {src.file_path}:{src.start_line}–{src.end_line} in Code Explorer
                            </button>
                          )}
                          <pre className="rounded-md border border-surface-200 dark:border-surface-800 bg-white dark:bg-surface-900 p-3 text-xs font-mono overflow-x-auto text-surface-800 dark:text-surface-200">
                            {src.snippet ||
                              'Snippet unavailable. Open the source file to inspect this reference.'}
                          </pre>
                        </div>
                      )
                    })}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}

      {!turns.length && (
        <div className="chat-suggestions">
          <h2>Start with a question</h2>
          {[
            'Where does execution start?',
            'How is configuration loaded?',
            'Which modules handle errors?',
          ].map((q) => (
            <button type="button" key={q} onClick={() => setQuestion(q)}>
              {q}
            </button>
          ))}
        </div>
      )}
      {streaming && (
        <button
          className="stop-generation"
          type="button"
          onClick={() => {
            streamSeqRef.current += 1
            streamAbortRef.current?.abort()
            streamAbortRef.current = null
            void streamReaderRef.current?.cancel().catch(() => {})
            setStreaming(false)
            setTurns((prev) =>
              prev.map((t, i) => (i === prev.length - 1 ? { ...t, interrupted: true } : t)),
            )
          }}
        >
          Stop Generation
        </button>
      )}
      {/* Ask input form */}
      <form onSubmit={handleAsk} className="chat-composer flex gap-2">
        <textarea
          aria-label="Message"
          rows={3}
          maxLength={4000}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault()
              e.currentTarget.form?.requestSubmit()
            }
          }}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Ask about the codebase (e.g., How does FastAPI handle dependency injection?)"
          disabled={!selectedRepoId || streaming}
          className="flex-1 rounded-lg border border-surface-300 dark:border-surface-700 bg-surface-50 dark:bg-surface-950 px-3.5 py-2 text-sm text-surface-900 dark:text-surface-100 focus:outline-none focus:ring-2 focus:ring-brand-500"
        />
        <Button
          type="submit"
          disabled={!selectedRepoId || !question.trim() || streaming}
          className="gap-1.5"
        >
          <Send className="w-4 h-4" />
          {streaming ? 'Streaming...' : 'Ask'}
        </Button>
      </form>
    </section>
  )
}

export default RagChatPanel
function ResponseText({ content }: { content: string }) {
  const parts = content.split(/(```[\s\S]*?(?:```|$))/g)
  const extensions: Record<string, string> = {
    python: 'py',
    javascript: 'js',
    typescript: 'ts',
    java: 'java',
    go: 'go',
    c: 'c',
    cpp: 'cpp',
    py: 'py',
    js: 'js',
    ts: 'ts',
  }
  return (
    <>
      {parts.map((part, i) => {
        if (!part.startsWith('```')) return <React.Fragment key={i}>{part}</React.Fragment>
        const newline = part.indexOf('\n')
        const language = part.slice(3, newline < 0 ? undefined : newline).trim()
        const code = newline < 0 ? '' : part.slice(newline + 1).replace(/```$/, '')
        return (
          <CodePreview
            key={i}
            path={'response.' + (extensions[language] || 'txt')}
            content={code}
          />
        )
      })}
    </>
  )
}

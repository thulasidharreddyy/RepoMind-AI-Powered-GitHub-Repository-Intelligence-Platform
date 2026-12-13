import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import RagChatPanel from './RagChatPanel'

interface Deferred<T> {
  promise: Promise<T>
  resolve: (value: T) => void
  reject: (reason?: unknown) => void
}

function createDeferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })

describe('RagChatPanel concurrency races & persisted provenance contract', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('ignores stale conversation detail response across repo switches and preserves persisted provenance distinction', async () => {
    const repoA = {
      id: 'repo-a',
      full_name: 'org/repo-alpha',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 10,
    }
    const repoB = {
      id: 'repo-b',
      full_name: 'org/repo-beta',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 20,
    }

    const convA = {
      id: 'conv-a-1',
      repository_id: 'repo-a',
      repository_full_name: 'org/repo-alpha',
      title: 'Alpha DI Question',
      model_name: 'qwen2.5:3b',
      message_count: 2,
      created_at: '2026-12-07T00:00:00Z',
      updated_at: '2026-12-07T00:00:00Z',
    }
    const convB = {
      id: 'conv-b-1',
      repository_id: 'repo-b',
      repository_full_name: 'org/repo-beta',
      title: 'Beta Auth Question',
      model_name: 'qwen2.5:3b',
      message_count: 2,
      created_at: '2026-12-07T00:00:00Z',
      updated_at: '2026-12-07T00:00:00Z',
    }

    const slowDetailA = createDeferred<Response>()

    // Matches actual GET /api/v1/chat/conversations/{id} schema (ConversationDetailResponse)
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repoA, repoB]))
      }
      if (url === '/api/v1/chat/conversations?repository_id=repo-a') {
        return Promise.resolve(jsonResponse([convA]))
      }
      if (url === '/api/v1/chat/conversations?repository_id=repo-b') {
        return Promise.resolve(jsonResponse([convB]))
      }
      if (url === '/api/v1/chat/conversations/conv-a-1') {
        return slowDetailA.promise
      }
      if (url === '/api/v1/chat/conversations/conv-b-1') {
        return Promise.resolve(
          jsonResponse({
            ...convB,
            embedding_model: 'BAAI/bge-small-en-v1.5',
            messages: [
              {
                id: 'm-b-1',
                role: 'user',
                content: 'How does Beta verify JWT?',
                model_name: null,
                retrieved_chunks_count: 0,
                latency_ms: null,
                prompt_tokens: null,
                completion_tokens: null,
                created_at: '2026-12-07T00:00:00Z',
                sources: [],
              },
              {
                id: 'm-b-2',
                role: 'assistant',
                content: 'Beta checks HS256 in [beta/auth.py:1-25].',
                model_name: 'qwen2.5:3b',
                retrieved_chunks_count: 3,
                latency_ms: 420,
                prompt_tokens: 180,
                completion_tokens: 24,
                created_at: '2026-12-07T00:00:01Z',
                sources: [
                  {
                    id: 'ref-b-1',
                    code_unit_id: '00000000-0000-0000-0000-0000000000b1',
                    rank: 1,
                    file_path: 'beta/auth.py',
                    language: 'python',
                    unit_type: 'function',
                    symbol_name: 'verify_jwt',
                    start_line: 1,
                    end_line: 25,
                    similarity_score: 0.92,
                    snippet: 'def verify_jwt(): pass',
                    cited_in_answer: true,
                    included_in_prompt: true,
                  },
                  {
                    id: 'ref-b-2',
                    code_unit_id: '00000000-0000-0000-0000-0000000000b2',
                    rank: 2,
                    file_path: 'beta/tokens.py',
                    language: 'python',
                    unit_type: 'function',
                    symbol_name: 'decode_claims',
                    start_line: 30,
                    end_line: 45,
                    similarity_score: 0.85,
                    snippet: 'def decode_claims(): pass',
                    cited_in_answer: false,
                    included_in_prompt: true,
                  },
                  {
                    id: 'ref-b-3',
                    code_unit_id: '00000000-0000-0000-0000-0000000000b3',
                    rank: 3,
                    file_path: 'beta/config.py',
                    language: 'python',
                    unit_type: 'class',
                    symbol_name: 'JwtSettings',
                    start_line: 10,
                    end_line: 20,
                    similarity_score: 0.71,
                    snippet: 'SECRET = ...',
                    cited_in_answer: false,
                    included_in_prompt: false,
                  },
                ],
              },
            ],
          })
        )
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`))
    })

    render(<RagChatPanel />)

    const alphaConvChip = await screen.findByText('Alpha DI Question')
    fireEvent.click(alphaConvChip)
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/chat/conversations/conv-a-1',
      expect.objectContaining({ signal: expect.any(AbortSignal) })
    )

    const select = screen.getByLabelText('Target Repository:') as HTMLSelectElement
    fireEvent.change(select, { target: { value: 'repo-b' } })

    const betaConvChip = await screen.findByText('Beta Auth Question')

    slowDetailA.resolve(
      jsonResponse({
        ...convA,
        messages: [
          {
            id: 'm-a-1',
            role: 'user',
            content: 'LEAKED OLD ALPHA QUESTION',
            retrieved_chunks_count: 0,
            created_at: '2026-12-07T00:00:00Z',
            sources: [],
          },
          {
            id: 'm-a-2',
            role: 'assistant',
            content: 'LEAKED OLD ALPHA ANSWER',
            retrieved_chunks_count: 0,
            created_at: '2026-12-07T00:00:01Z',
            sources: [],
          },
        ],
      })
    )

    await waitFor(() => {
      expect(screen.queryByText('LEAKED OLD ALPHA QUESTION')).toBeNull()
      expect(screen.queryByText('LEAKED OLD ALPHA ANSWER')).toBeNull()
    })

    fireEvent.click(betaConvChip)
    await screen.findByText(/Beta checks HS256/)

    const citedText = screen.getByTestId('validated-citations-section').textContent || ''
    const contextText = screen.getByTestId('retrieved-context-section').textContent || ''
    expect(citedText).toContain('beta/auth.py:1-25')
    expect(citedText).toContain('prompt-included')
    expect(contextText).toContain('beta/tokens.py:30-45')
    expect(contextText).toContain('included in prompt')
    expect(contextText).toContain('beta/config.py:10-20')
    expect(contextText).toContain('excluded by prompt budget')
  })

  it('isolates overlapping embedding sync indicators across repositories and blocks stale sync state leakage', async () => {
    const repoA = {
      id: 'repo-a',
      full_name: 'org/repo-alpha',
      status: 'ready',
      embedding_status: 'pending',
      embedded_units_count: 0,
    }
    const repoB = {
      id: 'repo-b',
      full_name: 'org/repo-beta',
      status: 'ready',
      embedding_status: 'pending',
      embedded_units_count: 0,
    }

    const syncADeferred = createDeferred<Response>()
    const syncBDeferred = createDeferred<Response>()

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repoA, repoB]))
      }
      if (url.startsWith('/api/v1/chat/conversations?')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/api/v1/repositories/repo-a/embeddings' && init?.method === 'POST') {
        return syncADeferred.promise
      }
      if (url === '/api/v1/repositories/repo-b/embeddings' && init?.method === 'POST') {
        return syncBDeferred.promise
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`))
    })

    render(<RagChatPanel />)

    const syncBtnA = await screen.findByRole('button', { name: /Generate Embeddings/i })
    fireEvent.click(syncBtnA)
    await screen.findByRole('button', { name: /Embedding\.\.\./i })

    // Switch to Repo B while Repo A is still syncing -> Repo B must show ready button, then start its own sync
    const select = screen.getByLabelText('Target Repository:') as HTMLSelectElement
    fireEvent.change(select, { target: { value: 'repo-b' } })

    const syncBtnB = await screen.findByRole('button', { name: /Generate Embeddings/i })
    fireEvent.click(syncBtnB)
    const busyB = await screen.findByRole('button', { name: /Embedding\.\.\./i })
    expect((busyB as HTMLButtonElement).disabled).toBe(true)

    // Repo A fails/completes first -> Repo B MUST stay marked as syncing and MUST NOT display Repo A error!
    syncADeferred.resolve(jsonResponse({ detail: 'Stale Repo A failure must not leak' }, 500))

    await waitFor(() => {
      const btnStillBusy = screen.getByRole('button', { name: /Embedding\.\.\./i }) as HTMLButtonElement
      expect(btnStillBusy.disabled).toBe(true)
      expect(screen.queryByText(/Stale Repo A failure/i)).toBeNull()
    })

    // Repo B completes -> clears only Repo B busy indicator
    syncBDeferred.resolve(jsonResponse({ repository_id: 'repo-b', embedding_status: 'ready' }))
    await waitFor(() => {
      const btnReady = screen.getByRole('button', { name: /Generate Embeddings/i }) as HTMLButtonElement
      expect(btnReady.disabled).toBe(false)
    })
  })

  it('does not suppress conversation list refresh on concurrent delete + embedding sync in the same repository', async () => {
    const repoA = {
      id: 'repo-a',
      full_name: 'org/repo-alpha',
      status: 'ready',
      embedding_status: 'pending',
      embedded_units_count: 0,
    }
    const convRemaining = {
      id: 'conv-keep',
      repository_id: 'repo-a',
      title: 'Kept Conversation',
      model_name: 'qwen2.5:3b',
      message_count: 2,
      created_at: '2026-12-07T00:00:00Z',
      updated_at: '2026-12-07T00:00:00Z',
    }
    const convDeleted = {
      id: 'conv-del',
      repository_id: 'repo-a',
      title: 'Delete While Syncing',
      model_name: 'qwen2.5:3b',
      message_count: 2,
      created_at: '2026-12-07T00:01:00Z',
      updated_at: '2026-12-07T00:01:00Z',
    }

    const syncDeferred = createDeferred<Response>()
    const deleteDeferred = createDeferred<Response>()
    let convs = [convDeleted, convRemaining]

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repoA]))
      }
      if (url === '/api/v1/chat/conversations?repository_id=repo-a') {
        return Promise.resolve(jsonResponse(convs))
      }
      if (url === '/api/v1/repositories/repo-a/embeddings' && init?.method === 'POST') {
        return syncDeferred.promise
      }
      if (url === '/api/v1/chat/conversations/conv-del' && init?.method === 'DELETE') {
        convs = [convRemaining]
        return deleteDeferred.promise
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`))
    })

    render(<RagChatPanel />)

    const delBtn = await screen.findByLabelText('Delete conversation Delete While Syncing')
    const syncBtn = await screen.findByRole('button', { name: /Generate Embeddings/i })

    // Start delete AND start embedding sync right after in the SAME repository
    fireEvent.click(delBtn)
    fireEvent.click(syncBtn)

    deleteDeferred.resolve(new Response(null, { status: 204 }))

    await waitFor(() => {
      expect(screen.queryByText('Delete While Syncing')).toBeNull()
      expect(screen.getByText('Kept Conversation')).toBeTruthy()
    })

    syncDeferred.resolve(jsonResponse({ repository_id: 'repo-a', embedding_status: 'ready' }))
    await waitFor(() => {
      expect(screen.getByText('Kept Conversation')).toBeTruthy()
    })
  })

  it('ignores stale conversation list responses returning out of order across rapid repository switches', async () => {
    const repoA = {
      id: 'repo-a',
      full_name: 'org/repo-alpha',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 5,
    }
    const repoB = {
      id: 'repo-b',
      full_name: 'org/repo-beta',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 8,
    }

    const slowListA = createDeferred<Response>()

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repoA, repoB]))
      }
      if (url === '/api/v1/chat/conversations?repository_id=repo-a') {
        return slowListA.promise
      }
      if (url === '/api/v1/chat/conversations?repository_id=repo-b') {
        return Promise.resolve(
          jsonResponse([
            {
              id: 'conv-b-keep',
              repository_id: 'repo-b',
              title: 'Repo B Authentic List Item',
              model_name: 'qwen2.5:3b',
              message_count: 2,
              created_at: '2026-12-07T00:00:00Z',
              updated_at: '2026-12-07T00:00:00Z',
            },
          ])
        )
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`))
    })

    render(<RagChatPanel />)

    // Repo A list is pending; switch quickly to Repo B
    await waitFor(() => {
      const sel = screen.getByLabelText('Target Repository:') as HTMLSelectElement
      expect(sel.value).toBe('repo-a')
    })

    fireEvent.change(screen.getByLabelText('Target Repository:'), { target: { value: 'repo-b' } })
    await screen.findByText('Repo B Authentic List Item')

    // Now resolve stale Repo A list late -> must NOT overwrite Repo B's list!
    slowListA.resolve(
      jsonResponse([
        {
          id: 'conv-a-stale',
          repository_id: 'repo-a',
          title: 'Stale Repo A List Item',
          model_name: 'qwen2.5:3b',
          message_count: 2,
          created_at: '2026-12-07T00:00:00Z',
          updated_at: '2026-12-07T00:00:00Z',
        },
      ])
    )

    await waitFor(() => {
      expect(screen.getByText('Repo B Authentic List Item')).toBeTruthy()
      expect(screen.queryByText('Stale Repo A List Item')).toBeNull()
    })
  })

  it('ignores streaming response completion after repository switch and handles New Chat cancellations', async () => {
    const repoA = {
      id: 'repo-a',
      full_name: 'org/repo-alpha',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 5,
    }
    const repoB = {
      id: 'repo-b',
      full_name: 'org/repo-beta',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 8,
    }

    const slowStreamChunk = createDeferred<ReadableStreamReadResult<Uint8Array>>()
    const encoder = new TextEncoder()

    const mockBody = {
      getReader: () => {
        let step = 0
        return {
          read: async () => {
            step += 1
            if (step === 1) {
              return {
                done: false,
                value: encoder.encode(
                  'event: metadata\ndata: {"grounded":true,"abstained":false,"model_name":"qwen2.5:3b","sources":[]}\n\n'
                ),
              }
            }
            if (step === 2) {
              return slowStreamChunk.promise
            }
            return { done: true, value: undefined }
          },
        }
      },
    }

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repoA, repoB]))
      }
      if (url.startsWith('/api/v1/chat/conversations?')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/api/v1/chat/stream') {
        return Promise.resolve({
          ok: true,
          status: 200,
          body: mockBody,
        } as unknown as Response)
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`))
    })

    render(<RagChatPanel />)

    await waitFor(() => {
      const sel = screen.getByLabelText('Target Repository:') as HTMLSelectElement
      expect(sel.value).toBe('repo-a')
    })

    const input = screen.getByPlaceholderText(/Ask about the codebase/i)
    fireEvent.change(input, { target: { value: 'Alpha slow question' } })
    fireEvent.submit(input.closest('form')!)

    await screen.findByText('Alpha slow question')

    // Switch repository to Repo B mid-stream
    fireEvent.change(screen.getByLabelText('Target Repository:'), { target: { value: 'repo-b' } })

    await waitFor(() => {
      expect(screen.queryByText('Alpha slow question')).toBeNull()
    })

    // Resolve delayed SSE done event from Repo A -> must NOT touch Repo B's chat or New Chat button
    slowStreamChunk.resolve({
      done: false,
      value: encoder.encode(
        'event: done\ndata: {"conversation_id":"conv-a-stream","answer":"LEAKED STREAM ANSWER","grounded":true,"abstained":false,"model_name":"qwen2.5:3b","sources":[]}\n\n'
      ),
    })

    await waitFor(() => {
      expect(screen.queryByText('LEAKED STREAM ANSWER')).toBeNull()
      expect(screen.queryByText('New Chat')).toBeNull()
    })
  })

  it('ignores out-of-order intra-repo conversation clicks and clears active conversation on New Chat', async () => {
    const repoA = {
      id: 'repo-a',
      full_name: 'org/repo-alpha',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 5,
    }
    const conv1 = {
      id: 'conv-1',
      repository_id: 'repo-a',
      title: 'Slow Conversation',
      model_name: 'qwen2.5:3b',
      message_count: 2,
      created_at: '2026-12-07T00:00:00Z',
      updated_at: '2026-12-07T00:00:00Z',
    }
    const conv2 = {
      id: 'conv-2',
      repository_id: 'repo-a',
      title: 'Fast Newer Conversation',
      model_name: 'qwen2.5:3b',
      message_count: 2,
      created_at: '2026-12-07T00:01:00Z',
      updated_at: '2026-12-07T00:01:00Z',
    }
    const slowConv1 = createDeferred<Response>()

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repoA]))
      }
      if (url === '/api/v1/chat/conversations?repository_id=repo-a') {
        return Promise.resolve(jsonResponse([conv1, conv2]))
      }
      if (url === '/api/v1/chat/conversations/conv-1') {
        return slowConv1.promise
      }
      if (url === '/api/v1/chat/conversations/conv-2') {
        return Promise.resolve(
          jsonResponse({
            ...conv2,
            messages: [
              { id: 'u2', role: 'user', content: 'Fast question', retrieved_chunks_count: 0, sources: [] },
              { id: 'a2', role: 'assistant', content: 'Fast answer', retrieved_chunks_count: 0, sources: [] },
            ],
          })
        )
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`))
    })

    render(<RagChatPanel />)

    const slowChip = await screen.findByText('Slow Conversation')
    const fastChip = await screen.findByText('Fast Newer Conversation')

    fireEvent.click(slowChip)
    fireEvent.click(fastChip)

    await screen.findByText('Fast answer')

    slowConv1.resolve(
      jsonResponse({
        ...conv1,
        messages: [
          { id: 'u1', role: 'user', content: 'Slow clobber question', retrieved_chunks_count: 0, sources: [] },
          { id: 'a1', role: 'assistant', content: 'Slow clobber answer', retrieved_chunks_count: 0, sources: [] },
        ],
      })
    )

    await waitFor(() => {
      expect(screen.getByText('Fast answer')).toBeTruthy()
      expect(screen.queryByText('Slow clobber answer')).toBeNull()
    })

    fireEvent.click(screen.getByText('New Chat'))
    await waitFor(() => {
      expect(screen.queryByText('Fast answer')).toBeNull()
    })
  })

  it('ignores stale fetchRepos response when a newer repo refresh wins and isolates stale delete errors on repo switch', async () => {
    const mkRepo = (id: string, fullName: string) => ({
      id,
      full_name: fullName,
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 5,
    })
    const repoA = mkRepo('repo-a', 'org/repo-a')
    const repoB = mkRepo('repo-b', 'org/repo-b')
    const convA = {
      id: 'conv-a',
      repository_id: 'repo-a',
      title: 'Repo A Conversation',
      model_name: 'qwen2.5:3b',
      message_count: 1,
      created_at: '2026-12-07T00:00:00Z',
      updated_at: '2026-12-07T00:00:00Z',
    }

    const slowRepos = createDeferred<Response>()
    const slowDeleteFail = createDeferred<Response>()
    let repoFetchCount = 0

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        repoFetchCount += 1
        if (repoFetchCount === 1) {
          return Promise.resolve(jsonResponse([repoA, repoB]))
        }
        if (repoFetchCount === 2) {
          return slowRepos.promise
        }
        return Promise.resolve(jsonResponse([repoA, repoB, mkRepo('repo-c', 'org/repo-c')]))
      }
      if (url === '/api/v1/chat/conversations?repository_id=repo-a') {
        return Promise.resolve(jsonResponse([convA]))
      }
      if (url === '/api/v1/chat/conversations?repository_id=repo-b') {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/api/v1/chat/conversations/conv-a' && init?.method === 'DELETE') {
        return slowDeleteFail.promise
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`))
    })

    render(<RagChatPanel />)

    await screen.findByText('Repo A Conversation')

    // Trigger slow repo list refresh, then immediately trigger a newer refresh that completes first
    const refreshBtn = screen.getByText('Refresh Repos')
    fireEvent.click(refreshBtn)
    fireEvent.click(refreshBtn)

    await screen.findByText(/org\/repo-c/)

    // Stale second fetch resolves with outdated single repo -> must NOT overwrite org/repo-c
    slowRepos.resolve(jsonResponse([repoA]))
    await waitFor(() => {
      expect(screen.getByText(/org\/repo-c/)).toBeTruthy()
    })

    // Start deleting conv-a on repo-a, switch to repo-b, then let old repo-a delete fail
    const deleteBtn = screen.getByLabelText('Delete conversation Repo A Conversation')
    fireEvent.click(deleteBtn)

    const select = screen.getByLabelText('Target Repository:') as HTMLSelectElement
    fireEvent.change(select, { target: { value: 'repo-b' } })

    await waitFor(() => {
      expect(select.value).toBe('repo-b')
    })

    slowDeleteFail.resolve(
      new Response(JSON.stringify({ detail: 'Repo A delete error must stay isolated' }), {
        status: 500,
        headers: { 'Content-Type': 'application/json' },
      })
    )

    await waitFor(() => {
      expect(screen.queryByText('Repo A delete error must stay isolated')).toBeNull()
    })
  })

  it('aborts active SSE stream cleanly when clicking New Chat mid-stream without leaking late tokens or stale sources', async () => {
    const repoA = {
      id: 'repo-a',
      full_name: 'org/repo-alpha',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 10,
    }

    const delayedTail = createDeferred<ReadableStreamReadResult<Uint8Array>>()
    const encoder = new TextEncoder()
    let readerCancelled = false
    let capturedSignal: AbortSignal | undefined

    const mockBody = {
      getReader: () => {
        let step = 0
        return {
          cancel: async () => {
            readerCancelled = true
          },
          read: async () => {
            step += 1
            if (step === 1) {
              return {
                done: false,
                value: encoder.encode(
                  'event: metadata\ndata: {"grounded":true,"abstained":false,"model_name":"qwen2.5:3b","sources":[{"rank":1,"file_path":"src/old.py","start_line":1,"end_line":5,"similarity_score":0.9,"cited_in_answer":false,"included_in_prompt":true}]}\n\n' +
                    'event: token\ndata: {"token":"Partial old answer "}\n\n'
                ),
              }
            }
            if (step === 2) {
              return delayedTail.promise
            }
            return { done: true, value: undefined }
          },
        }
      },
    }

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repoA]))
      }
      if (url === '/api/v1/chat/conversations?repository_id=repo-a') {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/api/v1/chat/stream') {
        capturedSignal = init?.signal as AbortSignal | undefined
        return Promise.resolve({
          ok: true,
          status: 200,
          body: mockBody,
        } as unknown as Response)
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`))
    })

    render(<RagChatPanel />)

    await waitFor(() => {
      const sel = screen.getByLabelText('Target Repository:') as HTMLSelectElement
      expect(sel.value).toBe('repo-a')
    })

    const input = screen.getByPlaceholderText(/Ask about the codebase/i)
    fireEvent.change(input, { target: { value: 'Streaming old question' } })
    fireEvent.submit(input.closest('form')!)

    // Wait until initial metadata + partial token render while stream is still in-flight
    await screen.findByText(/Partial old answer/)
    expect(screen.getByText('Streaming...')).toBeTruthy()
    expect(capturedSignal?.aborted).toBe(false)

    // Click New Chat WHILE SSE stream is actively stalled waiting on chunk 2
    fireEvent.click(screen.getByText('New Chat'))

    await waitFor(() => {
      expect(capturedSignal?.aborted).toBe(true)
      expect(readerCancelled).toBe(true)
      expect(screen.queryByText(/Partial old answer/)).toBeNull()
      expect(screen.queryByText('Streaming...')).toBeNull()
      expect(screen.queryByText('src/old.py:1-5')).toBeNull()
    })

    // Resolve delayed SSE tail with late tokens + done event -> must NEVER appear in new chat
    delayedTail.resolve({
      done: false,
      value: encoder.encode(
        'event: token\ndata: {"token":"LATE LEAKED TOKEN"}\n\n' +
          'event: done\ndata: {"conversation_id":"conv-old","answer":"Partial old answer LATE LEAKED ANSWER","grounded":true,"abstained":false,"model_name":"qwen2.5:3b","sources":[{"rank":1,"file_path":"src/leaked.py","start_line":10,"end_line":20,"similarity_score":0.95,"cited_in_answer":true,"included_in_prompt":true}]}\n\n'
      ),
    })

    await waitFor(() => {
      expect(screen.queryByText(/LATE LEAKED/)).toBeNull()
      expect(screen.queryByText('src/leaked.py:10-20')).toBeNull()
      expect(screen.queryByText('Streaming...')).toBeNull()
      expect(screen.getByRole('button', { name: 'Ask' })).toBeTruthy()
    })
  })
})

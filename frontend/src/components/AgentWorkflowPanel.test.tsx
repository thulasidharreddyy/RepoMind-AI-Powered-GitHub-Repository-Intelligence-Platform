import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import AgentWorkflowPanel from './AgentWorkflowPanel'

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

const sseResponse = (frames: string[]) => {
  const encoder = new TextEncoder()
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const f of frames) {
        controller.enqueue(encoder.encode(f))
      }
      controller.close()
    },
  })
  return new Response(stream, {
    status: 200,
    headers: { 'Content-Type': 'text/event-stream' },
  })
}

describe('AgentWorkflowPanel streaming, provenance & concurrency race safety', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('streams LangGraph step trace, validated citations, and provenance badges cleanly', async () => {
    const repo = {
      id: 'repo-1',
      full_name: 'org/repo-one',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 5,
    }

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repo]))
      }
      if (url.startsWith('/api/v1/agents/runs?repository_id=repo-1')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/api/v1/agents/stream' && init?.method === 'POST') {
        const donePayload = {
          run_id: 'run-1',
          repository_id: 'repo-1',
          repository_full_name: 'org/repo-one',
          query: 'find security issues',
          requested_agent: 'auto',
          routed_agent: 'security',
          routing_reason: 'Deterministic intent match: security',
          used_rag_bypass: false,
          evidence_available: true,
          grounded: false,
          grounding_status: 'partially_grounded',
          abstained: false,
          status: 'completed',
          steps_executed: 4,
          answer: 'SSRF checked in [app/security/validator.py:1-20].',
          findings: [
            {
              agent_name: 'security',
              category: 'confirmed_defect',
              summary: 'SSRF verified in [app/security/validator.py:1-20].',
              cited_sources: ['[app/security/validator.py:1-20]'],
              rejected_citations: [],
              evidence_verified: true,
              uncertainty_note: null,
            },
            {
              agent_name: 'security',
              category: 'potential_issue',
              summary: 'Potential unverified issue needing manual review.',
              cited_sources: ['[app/security/validator.py:1-20]'],
              rejected_citations: [],
              evidence_verified: false,
              uncertainty_note: 'Evidence did not directly confirm the specific claim; downgraded for manual verification.',
            },
          ],
          steps: [
            {
              step_index: 1,
              node_name: 'router',
              agent_name: 'security',
              summary: 'Routed to security agent',
              latency_ms: 1,
              status: 'completed',
            },
            {
              step_index: 2,
              node_name: 'gather_evidence',
              agent_name: 'security',
              tool_name: 'search_code',
              summary: 'Retrieved 2 verified chunks',
              latency_ms: 12,
              status: 'completed',
            },
          ],
          sources: [
            {
              rank: 1,
              file_path: 'app/security/validator.py',
              start_line: 1,
              end_line: 20,
              similarity_score: 0.92,
              cited_in_answer: true,
              included_in_prompt: true,
              agent_name: 'security',
              source_tool: 'search_code',
            },
            {
              rank: 2,
              file_path: 'app/utils/extra.py',
              start_line: 5,
              end_line: 15,
              similarity_score: 0.51,
              cited_in_answer: false,
              included_in_prompt: false,
              agent_name: 'gather_evidence',
              source_tool: 'search_code',
            },
          ],
          rejected_citations: ['[bogus.py:1-2]'],
        }
        return Promise.resolve(
          sseResponse([
            'event: metadata\ndata: {"routed_agent":"security","used_rag_bypass":false}\n\n',
            'event: step\ndata: {"step_index":1,"node_name":"router","summary":"Routed","latency_ms":1,"status":"completed"}\n\n',
            'event: token\ndata: {"token":"SSRF checked."}\n\n',
            `event: done\ndata: ${JSON.stringify(donePayload)}\n\n`,
          ])
        )
      }
      return Promise.resolve(jsonResponse({}))
    })

    render(<AgentWorkflowPanel />)

    await waitFor(() => {
      expect(screen.getByDisplayValue(/org\/repo-one/)).toBeTruthy()
    })

    const input = screen.getByLabelText('Agent analysis request')
    fireEvent.change(input, { target: { value: 'find security issues' } })
    fireEvent.click(screen.getByRole('button', { name: /Run Agent/i }))

    await waitFor(() => {
      expect(screen.getByText(/Route: security/i)).toBeTruthy()
      expect(screen.getByText('Partially Grounded')).toBeTruthy()
      expect(screen.getByText('confirmed_defect')).toBeTruthy()
      expect(screen.getByText('Claim & Evidence Verified')).toBeTruthy()
      expect(screen.getByText('potential_issue')).toBeTruthy()
      expect(screen.getByText('Unconfirmed (Manual Review)')).toBeTruthy()
      expect(screen.getByText(/4 logical steps, 2 trace events/)).toBeTruthy()
      expect(screen.getByText(/Validated Agent Citations \(1\)/i)).toBeTruthy()
      expect(screen.getByText('[security] app/security/validator.py:1-20')).toBeTruthy()
      expect(screen.getByText('included in prompt')).toBeTruthy()
      expect(screen.getByText('excluded by prompt budget')).toBeTruthy()
      expect(screen.getByText(/Rejected non-prompt \/ unverified citations: \[bogus\.py:1-2\]/)).toBeTruthy()
    })
  })

  it('ignores stale run-list and run-detail responses when switching repositories', async () => {
    const repoA = {
      id: 'repo-a',
      full_name: 'org/alpha',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 10,
    }
    const repoB = {
      id: 'repo-b',
      full_name: 'org/beta',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 12,
    }
    const slowRunsA = createDeferred<Response>()

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repoA, repoB]))
      }
      if (url === '/api/v1/agents/runs?repository_id=repo-a') {
        return slowRunsA.promise
      }
      if (url === '/api/v1/agents/runs?repository_id=repo-b') {
        return Promise.resolve(
          jsonResponse([
            {
              id: 'run-b-1',
              repository_id: 'repo-b',
              query: 'Beta architecture',
              routed_agent: 'architecture',
              used_rag_bypass: false,
              grounded: true,
              abstained: false,
              status: 'completed',
              steps_executed: 4,
              tool_calls_count: 3,
              created_at: '2026-12-12T00:00:00Z',
            },
          ])
        )
      }
      return Promise.resolve(jsonResponse({}))
    })

    render(<AgentWorkflowPanel />)

    const repoSelect = await waitFor(() => screen.getByLabelText('Target Repository'))
    await waitFor(() => expect((repoSelect as HTMLSelectElement).value).toBe('repo-a'))

    // Switch quickly to repo-b before repo-a run list resolves
    fireEvent.change(repoSelect, { target: { value: 'repo-b' } })

    await waitFor(() => {
      expect(screen.getByText('Beta architecture')).toBeTruthy()
    })

    // Resolve stale repo-a list AFTER switching to repo-b -> must NEVER overwrite repo-b history
    slowRunsA.resolve(
      jsonResponse([
        {
          id: 'run-a-stale',
          repository_id: 'repo-a',
          query: 'Alpha stale secret scan',
          routed_agent: 'security',
          used_rag_bypass: false,
          grounded: true,
          abstained: false,
          status: 'completed',
          steps_executed: 4,
          tool_calls_count: 3,
          created_at: '2026-12-12T00:00:00Z',
        },
      ])
    )

    await waitFor(() => {
      expect(screen.queryByText('Alpha stale secret scan')).toBeNull()
      expect(screen.getByText('Beta architecture')).toBeTruthy()
    })
  })

  it('cancels active SSE agent stream cleanly on repository switch and supports run delete refresh', async () => {
    const repoA = {
      id: 'repo-a',
      full_name: 'org/alpha',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 10,
    }
    const repoB = {
      id: 'repo-b',
      full_name: 'org/beta',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 10,
    }
    const slowStream = createDeferred<Response>()
    let bDeleted = false

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repoA, repoB]))
      }
      if (url === '/api/v1/agents/runs?repository_id=repo-a') {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/api/v1/agents/runs?repository_id=repo-b') {
        return Promise.resolve(
          jsonResponse(
            bDeleted
              ? []
              : [
                  {
                    id: 'run-b-del',
                    repository_id: 'repo-b',
                    query: 'Delete me run',
                    routed_agent: 'bug_analysis',
                    used_rag_bypass: false,
                    grounded: true,
                    abstained: false,
                    status: 'completed',
                    steps_executed: 4,
                    tool_calls_count: 2,
                    created_at: '2026-12-12T00:00:00Z',
                  },
                ]
          )
        )
      }
      if (url === '/api/v1/agents/stream') {
        return slowStream.promise
      }
      if (url === '/api/v1/agents/runs/run-b-del' && init?.method === 'DELETE') {
        bDeleted = true
        return Promise.resolve(new Response(null, { status: 204 }))
      }
      return Promise.resolve(jsonResponse({}))
    })

    render(<AgentWorkflowPanel />)
    const repoSelect = await waitFor(() => screen.getByLabelText('Target Repository'))
    await waitFor(() => expect((repoSelect as HTMLSelectElement).value).toBe('repo-a'))

    fireEvent.change(screen.getByLabelText('Agent analysis request'), {
      target: { value: 'find security issues' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Run Agent/i }))

    // Switch to repo-b mid-stream
    fireEvent.change(repoSelect, { target: { value: 'repo-b' } })
    await waitFor(() => {
      expect(screen.getByText('Delete me run')).toBeTruthy()
    })

    // Resolve stale repo-a SSE stream after switching -> must NOT contaminate repo-b view
    slowStream.resolve(
      sseResponse([
        'event: done\ndata: {"routed_agent":"security","answer":"Leaked Alpha Answer","steps":[],"sources":[]}\n\n',
      ])
    )
    await waitFor(() => {
      expect(screen.queryByText(/Leaked Alpha Answer/)).toBeNull()
    })

    // Delete run in repo-b and confirm clean refresh
    fireEvent.click(screen.getByLabelText('Delete run Delete me run'))
    await waitFor(() => {
      expect(screen.queryByText('Delete me run')).toBeNull()
      expect(screen.getByText(/No saved agent runs for this repository yet/)).toBeTruthy()
    })
  })

  it('aborts active SSE agent stream cleanly when clicking New Analysis mid-stream', async () => {
    const repo = {
      id: 'repo-c1-agent',
      full_name: 'org/agent-stream-abort',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 5,
    }

    const encoder = new TextEncoder()
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null
    let streamCancelled = false
    let capturedSignal: AbortSignal | undefined

    const activeStream = new ReadableStream<Uint8Array>({
      start(controller) {
        streamController = controller
      },
      cancel() {
        streamCancelled = true
      },
    })

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repo]))
      }
      if (url.startsWith('/api/v1/agents/runs?repository_id=repo-c1-agent')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/api/v1/agents/stream') {
        capturedSignal = init?.signal ?? undefined
        return Promise.resolve(
          new Response(activeStream, {
            status: 200,
            headers: { 'Content-Type': 'text/event-stream' },
          })
        )
      }
      return Promise.resolve(jsonResponse({}))
    })

    render(<AgentWorkflowPanel />)
    await waitFor(() => expect(screen.getByRole('button', { name: /Run Agent/i })).toBeTruthy())

    fireEvent.change(screen.getByLabelText('Agent analysis request'), {
      target: { value: 'find security issues' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Run Agent/i }))

    await waitFor(() => {
      expect(streamController).not.toBeNull()
    })

    streamController!.enqueue(
      encoder.encode(
        'event: step\ndata: {"step_index":1,"node_name":"router","agent_name":"security","summary":"Route: security"}\n\n' +
          'event: token\ndata: {"token":"Partial security Finding [app/auth.py:1-5] "}\n\n'
      )
    )

    await waitFor(() => {
      expect(screen.getByText(/Partial security Finding/)).toBeTruthy()
      expect(screen.getByRole('button', { name: /Running\.\.\./i })).toBeTruthy()
    })

    // Click New Analysis while SSE stream is actively open and streaming
    fireEvent.click(screen.getByRole('button', { name: /New Analysis/i }))

    await waitFor(() => {
      expect(capturedSignal?.aborted).toBe(true)
      expect(streamCancelled).toBe(true)
      expect(screen.queryByText(/Partial security Finding/)).toBeNull()
      expect(screen.queryByRole('button', { name: /Running\.\.\./i })).toBeNull()
    })

    // Late enqueue / done after New Analysis must never leak into the cleared view
    try {
      streamController!.enqueue(
        encoder.encode(
          'event: token\ndata: {"token":"LATE AGENT TOKEN "}\n\n' +
            'event: done\ndata: {"routed_agent":"security","answer":"LATE AGENT DONE","grounded":true,"grounding_status":"grounded","steps":[],"findings":[{"severity":"high","category":"confirmed_defect","title":"Leaked","detail":"x","evidence":"app/auth.py:1-5"}],"sources":[{"id":"s1","agent_name":"security","file_path":"app/auth.py","start_line":1,"end_line":5,"included_in_prompt":true,"cited_in_answer":true}]}\n\n'
        )
      )
      streamController!.close()
    } catch {
      // Closed/cancelled stream throws TypeError on enqueue in standard Web Streams
    }

    await new Promise((r) => setTimeout(r, 20))
    expect(screen.queryByText(/LATE AGENT TOKEN/)).toBeNull()
    expect(screen.queryByText(/LATE AGENT DONE/)).toBeNull()
    expect(screen.queryByText(/app\/auth\.py:1-5/)).toBeNull()
    expect(screen.getByRole('button', { name: /Run Agent/i })).toBeTruthy()
  })

  it('preserves replacement stream reader ownership when canceling mid-stream via New Analysis', async () => {
    const repo = {
      id: 'repo-c1-replace',
      full_name: 'org/agent-stream-replace',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 5,
    }

    const encoder = new TextEncoder()
    let callCount = 0
    let firstController: ReadableStreamDefaultController<Uint8Array> | null = null
    let secondController: ReadableStreamDefaultController<Uint8Array> | null = null
    let secondCancelled = false
    const delayedFirstReadClose = createDeferred<Response>()

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repo]))
      }
      if (url.startsWith('/api/v1/agents/runs?repository_id=repo-c1-replace')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/api/v1/agents/stream') {
        callCount += 1
        if (callCount === 1) {
          return delayedFirstReadClose.promise
        }
        const secondStream = new ReadableStream<Uint8Array>({
          start(controller) {
            secondController = controller
          },
          cancel() {
            secondCancelled = true
          },
        })
        return Promise.resolve(
          new Response(secondStream, {
            status: 200,
            headers: { 'Content-Type': 'text/event-stream' },
          })
        )
      }
      return Promise.resolve(jsonResponse({}))
    })

    render(<AgentWorkflowPanel />)
    await waitFor(() => expect(screen.getByRole('button', { name: /Run Agent/i })).toBeTruthy())

    // Start Stream #1 (fetch resolves late)
    fireEvent.change(screen.getByLabelText('Agent analysis request'), {
      target: { value: 'first slow audit' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Run Agent/i }))

    // Click New Analysis before Stream #1 fetch even resolves, then immediately start Stream #2
    fireEvent.click(screen.getByRole('button', { name: /New Analysis/i }))
    fireEvent.change(screen.getByLabelText('Agent analysis request'), {
      target: { value: 'second replacement audit' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Run Agent/i }))

    await waitFor(() => {
      expect(secondController).not.toBeNull()
      expect(screen.getByRole('button', { name: /Running\.\.\./i })).toBeTruthy()
    })

    // Now Stream #1 resolves and runs its cleanup/finally — must NOT clear Stream #2 reader or state!
    const firstStream = new ReadableStream<Uint8Array>({
      start(controller) {
        firstController = controller
      },
    })
    delayedFirstReadClose.resolve(
      new Response(firstStream, {
        status: 200,
        headers: { 'Content-Type': 'text/event-stream' },
      })
    )
    await waitFor(() => {
      expect(firstController).not.toBeNull()
    })

    // Stream #2 must still receive its own output and remain controllable (New Analysis cancels Stream #2)
    secondController!.enqueue(
      encoder.encode('event: token\ndata: {"token":"Second Stream Active "}\n\n')
    )
    await waitFor(() => {
      expect(screen.getByText(/Second Stream Active/)).toBeTruthy()
      expect(screen.getByRole('button', { name: /Running\.\.\./i })).toBeTruthy()
    })

    fireEvent.click(screen.getByRole('button', { name: /New Analysis/i }))
    await waitFor(() => {
      expect(secondCancelled).toBe(true)
    })
  })

  it('displays backend downgraded potential_issue classification and uncertainty note faithfully', async () => {
    const repo = {
      id: 'repo-a4-ui',
      full_name: 'org/a4-sec',
      status: 'ready',
      embedding_status: 'ready',
      embedded_units_count: 4,
    }

    vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repo]))
      }
      if (url.startsWith('/api/v1/agents/runs?repository_id=repo-a4-ui')) {
        return Promise.resolve(jsonResponse([]))
      }
      if (url === '/api/v1/agents/stream' && init?.method === 'POST') {
        const donePayload = {
          run_id: 'run-a4-downgraded',
          repository_id: 'repo-a4-ui',
          repository_full_name: 'org/a4-sec',
          query: 'check open redirect risk',
          requested_agent: 'security',
          routed_agent: 'security',
          routing_reason: 'User explicitly requested security',
          used_rag_bypass: false,
          evidence_available: true,
          grounded: false,
          grounding_status: 'partially_grounded',
          abstained: false,
          status: 'completed',
          steps_executed: 3,
          answer: '- validate_redirect_url permits an open redirect in [app/security/redirect.py:1-15].',
          findings: [
            {
              agent_name: 'security',
              category: 'potential_issue',
              summary: 'validate_redirect_url permits an open redirect in [app/security/redirect.py:1-15].',
              cited_sources: ['[app/security/redirect.py:1-15]'],
              rejected_citations: [],
              evidence_verified: false,
              uncertainty_note:
                'Open redirect claim lacks an HTTP redirect sink or Location header in cited code.',
            },
          ],
          steps: [],
          sources: [
            {
              rank: 1,
              file_path: 'app/security/redirect.py',
              start_line: 1,
              end_line: 15,
              similarity_score: 0.9,
              cited_in_answer: true,
              included_in_prompt: true,
              agent_name: 'security',
              source_tool: 'search_code',
            },
          ],
          rejected_citations: [],
        }
        return Promise.resolve(
          sseResponse([`event: done\ndata: ${JSON.stringify(donePayload)}\n\n`])
        )
      }
      return Promise.resolve(jsonResponse({}))
    })

    render(<AgentWorkflowPanel />)
    await waitFor(() => expect(screen.getByRole('button', { name: /Run Agent/i })).toBeTruthy())

    fireEvent.change(screen.getByLabelText('Agent analysis request'), {
      target: { value: 'check open redirect risk' },
    })
    fireEvent.click(screen.getByRole('button', { name: /Run Agent/i }))

    await waitFor(() => {
      expect(screen.getByText('Partially Grounded')).toBeTruthy()
      expect(screen.getByText('potential_issue')).toBeTruthy()
      expect(screen.getByText('Unconfirmed (Manual Review)')).toBeTruthy()
      expect(
        screen.getByText(
          'Open redirect claim lacks an HTTP redirect sink or Location header in cited code.'
        )
      ).toBeTruthy()
      expect(screen.queryByText('confirmed_defect')).toBeNull()
    })
  })
})

import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ComparisonPanel from './ComparisonPanel'

const encoder = new TextEncoder()

function makeSseStream(events: Array<{ event: string; data: unknown }>) {
  const payload = events
    .map((e) => `event: ${e.event}\ndata: ${JSON.stringify(e.data)}\n\n`)
    .join('')
  return new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(encoder.encode(payload))
      controller.close()
    },
  })
}

const REPO_A = {
  id: 'aaaa1111-1111-1111-1111-111111111111',
  full_name: 'tiangolo/fastapi',
  status: 'ready',
  embedding_status: 'ready',
}

const REPO_B = {
  id: 'bbbb2222-2222-2222-2222-222222222222',
  full_name: 'pallets/flask',
  status: 'ready',
  embedding_status: 'ready',
}

describe('ComparisonPanel (Phase 7 Multi-Repository Comparison)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  afterEach(() => {
    cleanup()
  })

  it('streams dual-repo metrics, side-namespaced citations, and grounded status cleanly', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/v1/repositories') {
        return new Response(JSON.stringify([REPO_A, REPO_B]), { status: 200 })
      }
      if (url === '/api/v1/comparisons' && (!init?.method || init.method === 'GET')) {
        return new Response(JSON.stringify([]), { status: 200 })
      }
      if (url === '/api/v1/comparisons/stream' && init?.method === 'POST') {
        return new Response(
          makeSseStream([
            {
              event: 'metadata',
              data: {
                comparison_id: 'cmp-1',
                repository_a_id: REPO_A.id,
                repository_b_id: REPO_B.id,
                repository_a_full_name: REPO_A.full_name,
                repository_b_full_name: REPO_B.full_name,
                focus_areas: ['tech_stack', 'architecture'],
              },
            },
            {
              event: 'metrics',
              data: {
                repo_a_metrics: {
                  repository_side: 'A',
                  full_name: 'tiangolo/fastapi',
                  total_files: 120,
                  parsed_files: 110,
                  total_code_units: 420,
                  languages: { python: 110 },
                  unit_types: { function: 250, class: 80 },
                  top_directories: { fastapi: 85 },
                  docstring_coverage_pct: 88.5,
                  detected_manifests: ['pyproject.toml'],
                  top_imports: ['starlette', 'pydantic'],
                  detected_frameworks: ['Starlette', 'Pydantic'],
                },
                repo_b_metrics: {
                  repository_side: 'B',
                  full_name: 'pallets/flask',
                  total_files: 95,
                  parsed_files: 90,
                  total_code_units: 310,
                  languages: { python: 90 },
                  unit_types: { function: 190, class: 60 },
                  top_directories: { src: 70 },
                  docstring_coverage_pct: 91.0,
                  detected_manifests: ['pyproject.toml'],
                  top_imports: ['werkzeug', 'jinja2'],
                  detected_frameworks: ['Flask'],
                },
              },
            },
            {
              event: 'token',
              data: { token: 'FastAPI uses ASGI [A:fastapi/routing.py:10-40].' },
            },
            {
              event: 'done',
              data: {
                id: 'cmp-1',
                repository_a_id: REPO_A.id,
                repository_b_id: REPO_B.id,
                repository_a_full_name: REPO_A.full_name,
                repository_b_full_name: REPO_B.full_name,
                query: 'Compare routing',
                focus_areas: ['tech_stack', 'architecture'],
                status: 'completed',
                evidence_available: true,
                grounded: true,
                grounding_status: 'grounded',
                abstained: false,
                summary_markdown:
                  'FastAPI uses ASGI [A:fastapi/routing.py:10-40] and Flask uses WSGI [B:src/flask/app.py:5-25]. Unverified [B:wrong.py:1-2].',
                comparison_result: {
                  overview: 'Async ASGI vs WSGI design.',
                  axes: [
                    {
                      dimension: 'tech_stack',
                      summary: 'Starlette + Pydantic vs Werkzeug + Jinja2.',
                      repo_a_highlights: [],
                      repo_b_highlights: [],
                      key_differences: [],
                      cited_sources_a: ['[A:fastapi/routing.py:10-40]'],
                      cited_sources_b: ['[B:src/flask/app.py:5-25]'],
                    },
                  ],
                  similarities: [],
                  differences: [],
                  tradeoffs: [],
                },
                repo_a_validated_citations_count: 1,
                repo_b_validated_citations_count: 1,
                rejected_citations: [],
                sources: [
                  {
                    repository_side: 'A',
                    rank: 1,
                    file_path: 'fastapi/routing.py',
                    start_line: 10,
                    end_line: 40,
                    similarity_score: 0.91,
                    included_in_prompt: true,
                    cited_in_answer: true,
                    snippet: 'class APIRouter: pass',
                  },
                  {
                    repository_side: 'B',
                    rank: 1,
                    file_path: 'src/flask/app.py',
                    start_line: 5,
                    end_line: 25,
                    similarity_score: 0.89,
                    included_in_prompt: true,
                    cited_in_answer: true,
                    snippet: 'class Flask: pass',
                  },
                ],
                created_at: '2026-12-15T02:00:00Z',
              },
            },
          ]),
          { status: 200 }
        )
      }
      return new Response('{}', { status: 404 })
    })
    vi.stubGlobal('fetch', fetchMock)

    const openSource = vi.fn()
    render(<ComparisonPanel onOpenSource={openSource} />)

    await waitFor(() => {
      const selA = screen.getByLabelText('Repository A') as HTMLSelectElement
      const selB = screen.getByLabelText('Repository B') as HTMLSelectElement
      expect(selA.value).toBe(REPO_A.id)
      expect(selB.value).toBe(REPO_B.id)
    })

    fireEvent.click(screen.getByRole('button', { name: /Compare Repositories/i }))

    await waitFor(() => {
      expect(screen.getByText(/Grounded \(Both Repos Cited\)/i)).toBeTruthy()
      expect(screen.getAllByText(/\[A:fastapi\/routing\.py:10-40\]/).length).toBeGreaterThanOrEqual(2)
      expect(screen.getAllByText(/\[B:src\/flask\/app\.py:5-25\]/).length).toBeGreaterThanOrEqual(2)
      expect(screen.getByText(/Starlette, Pydantic/)).toBeTruthy()
    })
    fireEvent.change(screen.getByLabelText('Repository B'), { target: { value: '' } })
    fireEvent.click(screen.getAllByRole('button', { name: '[B:src/flask/app.py:5-25]' })[0])
    expect(openSource).toHaveBeenCalledWith(REPO_B.id, expect.objectContaining({
      file_path: 'src/flask/app.py',
      start_line: 5,
      end_line: 25,
    }))
    expect(screen.queryByRole('button', { name: '[B:wrong.py:1-2]' })).toBeNull()
  })

  it('prevents same-repository comparison and supports partially_grounded history load + delete', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/v1/repositories') {
        return new Response(JSON.stringify([REPO_A, REPO_B]), { status: 200 })
      }
      if (url === '/api/v1/comparisons' && (!init?.method || init.method === 'GET')) {
        return new Response(
          JSON.stringify([
            {
              id: 'cmp-hist-1',
              repository_a_id: null,
              repository_b_id: REPO_B.id,
              repository_a_full_name: 'deleted/repo-a',
              repository_b_full_name: 'pallets/flask',
              query: 'Compare routing',
              focus_areas: ['architecture'],
              status: 'completed',
              evidence_available: true,
              grounded: false,
              grounding_status: 'partially_grounded',
              abstained: false,
              created_at: '2026-12-15T02:00:00Z',
            },
          ]),
          { status: 200 }
        )
      }
      if (url === '/api/v1/comparisons/cmp-hist-1' && (!init?.method || init.method === 'GET')) {
        return new Response(
          JSON.stringify({
            id: 'cmp-hist-1',
            repository_a_id: null,
            repository_b_id: REPO_B.id,
            repository_a_full_name: 'deleted/repo-a',
            repository_b_full_name: 'pallets/flask',
            query: 'Compare routing',
            focus_areas: ['architecture'],
            status: 'completed',
            evidence_available: true,
            grounded: false,
            grounding_status: 'partially_grounded',
            abstained: false,
            summary_markdown: 'Only B cited [B:src/flask/app.py:5-25].',
            repo_a_validated_citations_count: 0,
            repo_b_validated_citations_count: 1,
            rejected_citations: [],
            sources: [
              {
                repository_side: 'B',
                rank: 1,
                file_path: 'src/flask/app.py',
                start_line: 5,
                end_line: 25,
                similarity_score: 0.9,
                included_in_prompt: true,
                cited_in_answer: true,
              },
            ],
            created_at: '2026-12-15T02:00:00Z',
          }),
          { status: 200 }
        )
      }
      if (url === '/api/v1/comparisons/cmp-hist-1' && init?.method === 'DELETE') {
        return new Response(null, { status: 204 })
      }
      return new Response('{}', { status: 404 })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<ComparisonPanel />)

    await waitFor(() => {
      expect(screen.getByText(/deleted\/repo-a vs pallets\/flask/)).toBeTruthy()
    })

    // Switching Repo B to equal Repo A disables compare button
    fireEvent.change(screen.getByLabelText('Repository B'), { target: { value: REPO_A.id } })
    expect(screen.getByText(/Select two distinct repositories/i)).toBeTruthy()
    expect(
      (screen.getByRole('button', { name: /Compare Repositories/i }) as HTMLButtonElement).disabled
    ).toBe(true)

    // Click saved historical comparison (survives deleted Repo A!)
    fireEvent.click(screen.getByRole('button', { name: /Compare routing/i }))
    await waitFor(() => {
      expect(screen.getByText('Partially Grounded')).toBeTruthy()
      expect(screen.getByText(/Verified refs — A: 0 · B: 1/)).toBeTruthy()
    })

    // Delete comparison
    fireEvent.click(
      screen.getByRole('button', { name: /Delete comparison deleted\/repo-a vs pallets\/flask/i })
    )
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/comparisons/cmp-hist-1',
        expect.objectContaining({ method: 'DELETE' })
      )
    })
  })

  it('cancels active SSE stream cleanly when clicking Cancel Comparison mid-stream', async () => {
    let readerCancelled = false
    const blockingStream = new ReadableStream<Uint8Array>({
      pull() {
        return new Promise(() => {})
      },
      cancel() {
        readerCancelled = true
      },
    })

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString()
      if (url === '/api/v1/repositories') {
        return new Response(JSON.stringify([REPO_A, REPO_B]), { status: 200 })
      }
      if (url === '/api/v1/comparisons') {
        return new Response(JSON.stringify([]), { status: 200 })
      }
      if (url === '/api/v1/comparisons/stream' && init?.method === 'POST') {
        return new Response(blockingStream, { status: 200 })
      }
      return new Response('{}', { status: 404 })
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<ComparisonPanel />)

    await waitFor(() => {
      expect((screen.getByLabelText('Repository B') as HTMLSelectElement).value).toBe(REPO_B.id)
    })

    fireEvent.click(screen.getByRole('button', { name: /Compare Repositories/i }))

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Cancel Comparison/i })).toBeTruthy()
    })

    fireEvent.click(screen.getByRole('button', { name: /Cancel Comparison/i }))

    await waitFor(() => {
      expect(readerCancelled).toBe(true)
      expect(screen.queryByRole('button', { name: /Cancel Comparison/i })).toBeNull()
    })
  })
})

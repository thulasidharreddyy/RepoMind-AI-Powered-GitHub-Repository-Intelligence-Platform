import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import mermaid from 'mermaid'
import DependencyGraphPanel, { type DependencyGraphResponse } from './DependencyGraphPanel'
import { sanitizeMermaidSvg } from '@/utils/mermaidSanitizer'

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

beforeAll(() => {
  if (typeof globalThis.ResizeObserver === 'undefined') {
    globalThis.ResizeObserver = class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    }
  }
})

const sampleGraphPayload = (repoId = 'repo-1'): DependencyGraphResponse => ({
  repository_id: repoId,
  full_name: 'org/sample-py',
  status: 'ready',
  default_branch: 'main',
  supported_languages: ['c', 'cpp', 'go', 'java', 'javascript', 'python', 'typescript'],
  limitations: ['Static Phase 3 import extraction only.'],
  nodes: [
    {
      id: 'file:app/main.py',
      label: 'main.py',
      file_path: 'app/main.py',
      node_type: 'file',
      language: 'python',
      metadata: {
        directory: 'app',
        in_degree: 0,
        out_degree: 2,
        in_cycle: false,
      },
    },
    {
      id: 'file:app/config.py',
      label: 'config.py',
      file_path: 'app/config.py',
      node_type: 'file',
      language: 'python',
      metadata: {
        directory: 'app',
        in_degree: 1,
        out_degree: 0,
        in_cycle: false,
      },
    },
    {
      id: 'unresolved:python:.missing',
      label: '.missing',
      file_path: null,
      node_type: 'unresolved_module',
      language: 'python',
      metadata: {
        module_name: '.missing',
        in_degree: 1,
        out_degree: 0,
        in_cycle: false,
        resolution_note: 'relative_module_not_found_in_repository',
      },
    },
  ],
  edges: [
    {
      id: 'edge:file:app/main.py->file:app/config.py:imports_file',
      source: 'file:app/main.py',
      target: 'file:app/config.py',
      relationship_type: 'imports_file',
      resolved: true,
      metadata: { import_count: 1, specifiers: ['app.config'], line_numbers: [1] },
    },
    {
      id: 'edge:file:app/main.py->unresolved:python:.missing:unresolved_import',
      source: 'file:app/main.py',
      target: 'unresolved:python:.missing',
      relationship_type: 'unresolved_import',
      resolved: false,
      metadata: { import_count: 1, specifiers: ['.missing'], line_numbers: [2] },
    },
  ],
  stats: {
    total_files_considered: 2,
    total_nodes: 3,
    total_edges: 2,
    displayed_nodes: 3,
    displayed_edges: 2,
    internal_file_nodes: 2,
    external_module_nodes: 0,
    unresolved_module_nodes: 1,
    internal_edges: 1,
    external_edges: 0,
    unresolved_edges: 1,
    cycle_groups_count: 0,
    cyclic_nodes_count: 0,
    cyclic_edges_count: 0,
    languages: { python: 2 },
    truncated: false,
  },
  mermaid_diagram: 'flowchart LR\n  N0["app/main.py"]\n  N1["app/config.py"]\n  N0 --> N1',
  mermaid_truncated: false,
  mermaid_warning: null,
  empty_reason: null,
})

describe('DependencyGraphPanel (Phase 8 React Flow + Mermaid)', () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('renders graph nodes, node selection details, incoming/outgoing deps, sanitized Mermaid SVG, and back navigation', async () => {
    vi.spyOn(mermaid, 'initialize').mockImplementation(() => {})
    vi.spyOn(mermaid, 'render').mockResolvedValue({
      svg: '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script><g onclick="evil()"><text>N0</text></g></svg>',
      diagramType: 'flowchart-v2',
    })

    const repo = { id: 'repo-1', full_name: 'org/sample-py', status: 'ready' }
    const onNavigateBack = vi.fn()

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(jsonResponse([repo]))
      }
      if (url.startsWith('/api/v1/repositories/repo-1/dependency-graph')) {
        return Promise.resolve(jsonResponse(sampleGraphPayload('repo-1')))
      }
      return Promise.resolve(jsonResponse({}, 404))
    })

    render(<DependencyGraphPanel onNavigateToRepository={onNavigateBack} />)

    // Wait for graph nodes and React Flow container to render
    await waitFor(() => {
      expect(screen.getByTestId('react-flow-canvas')).toBeTruthy()
      expect(screen.getByText('Outgoing Dependencies (2)')).toBeTruthy()
    })

    // Select child node (`app/config.py`) via its outgoing dependency entry and inspect Incoming Dependents
    const outgoingTargetBtn = screen.getByTestId('node-details-panel').querySelectorAll('button')
    const configBtn = Array.from(outgoingTargetBtn).find((b) =>
      b.textContent?.includes('app/config.py'),
    )
    expect(configBtn).toBeTruthy()
    fireEvent.click(configBtn!)

    await waitFor(() => {
      expect(screen.getByText('Incoming Dependents (1)')).toBeTruthy()
      expect(screen.getByText('Outgoing Dependencies (0)')).toBeTruthy()
    })

    // Verify sanitized Mermaid SVG stripped `<script>` and `onclick`
    await waitFor(() => {
      const svgBox = screen.getByTestId('mermaid-svg-container')
      expect(svgBox.innerHTML).toContain('<svg')
      expect(svgBox.innerHTML).not.toContain('<script')
      expect(svgBox.innerHTML).not.toContain('onclick')
    })

    // Navigate back to repository
    fireEvent.click(screen.getByRole('button', { name: /Back to Repository/i }))
    expect(onNavigateBack).toHaveBeenCalledWith('repo-1')
  })

  it('handles loading state, empty graph state, error state, and invalid Mermaid gracefully', async () => {
    const graphDeferred = createDeferred<Response>()
    const emptyPayload = sampleGraphPayload('repo-empty')
    emptyPayload.nodes = []
    emptyPayload.edges = []
    emptyPayload.mermaid_diagram = null
    emptyPayload.empty_reason = 'No parsed source files or import relationships found.'

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(
          jsonResponse([
            { id: 'repo-empty', full_name: 'org/empty', status: 'ready' },
            { id: 'repo-err', full_name: 'org/busy', status: 'deleting' },
          ]),
        )
      }
      if (url.startsWith('/api/v1/repositories/repo-empty/dependency-graph')) {
        return graphDeferred.promise
      }
      if (url.startsWith('/api/v1/repositories/repo-err/dependency-graph')) {
        return Promise.resolve(jsonResponse({ detail: 'Repository is currently deleting.' }, 409))
      }
      return Promise.resolve(jsonResponse({}, 404))
    })

    render(<DependencyGraphPanel />)

    // Loading state visible while graph fetch is pending
    await waitFor(() => {
      expect(screen.getByText('Loading dependency graph...')).toBeTruthy()
    })

    graphDeferred.resolve(jsonResponse(emptyPayload))

    // Empty state displayed cleanly
    await waitFor(() => {
      expect(screen.getByTestId('empty-graph-state')).toBeTruthy()
      expect(screen.getByText('No dependency graph data available')).toBeTruthy()
    })

    // Switch repository to trigger 409 error state
    fireEvent.change(screen.getByLabelText('Repository'), { target: { value: 'repo-err' } })
    await waitFor(() => {
      expect(screen.getByRole('alert').textContent).toContain('Repository is currently deleting.')
    })

    // Direct XML sanitizer verification against foreignObject & javascript: URI
    const cleaned = sanitizeMermaidSvg(
      '<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><div>xss</div></foreignObject><a href="javascript:alert(1)">ok</a></svg>',
    )
    expect(cleaned).not.toContain('foreignObject')
    expect(cleaned).not.toContain('javascript:')
  })

  it('handles invalid or rejected Mermaid rendering cleanly by displaying safe plain-text source', async () => {
    vi.spyOn(mermaid, 'initialize').mockImplementation(() => {})
    vi.spyOn(mermaid, 'render').mockRejectedValue(new Error('Parse error on line 2'))

    const payload = sampleGraphPayload('repo-mmd-err')
    payload.mermaid_truncated = true
    payload.mermaid_warning = 'Mermaid view shows top 50 nodes.'

    vi.spyOn(globalThis, 'fetch').mockImplementation((input) => {
      const url = String(input)
      if (url === '/api/v1/repositories') {
        return Promise.resolve(
          jsonResponse([{ id: 'repo-mmd-err', full_name: 'org/mmd', status: 'ready' }]),
        )
      }
      if (url.startsWith('/api/v1/repositories/repo-mmd-err/dependency-graph')) {
        return Promise.resolve(jsonResponse(payload))
      }
      return Promise.resolve(jsonResponse({}, 404))
    })

    render(<DependencyGraphPanel />)

    await waitFor(() => {
      expect(screen.getByRole('status').textContent).toContain(
        'Unable to render Mermaid SVG: Parse error on line 2',
      )
      expect(screen.getByTestId('mermaid-source-preview').textContent).toContain('flowchart LR')
      expect(screen.getByText('Mermaid view shows top 50 nodes.')).toBeTruthy()
    })
  })
  it('keeps the requested repository and opens only backend file and import locations', async () => {
    const open = vi.fn()
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input) === '/api/v1/repositories')
        return jsonResponse([
          { id: 'other', full_name: 'org/other', status: 'ready' },
          { id: 'repo-1', full_name: 'org/sample-py', status: 'ready' },
        ])
      return jsonResponse(sampleGraphPayload())
    })
    render(<DependencyGraphPanel initialRepoId="repo-1" initialView="graph" onOpenSource={open} />)
    await screen.findByText('Outgoing Dependencies (2)')
    expect((screen.getByLabelText('Repository') as HTMLSelectElement).value).toBe('repo-1')
    expect((screen.getByLabelText('Language') as HTMLSelectElement).value).toBe('')
    expect((screen.getByLabelText('Path Prefix') as HTMLInputElement).value).toBe('')
    const requests = vi.mocked(globalThis.fetch).mock.calls.filter(([url])=>String(url).includes('/dependency-graph'))
    expect(requests.length).toBeGreaterThan(0)
    expect(requests.every(([url])=>!String(url).includes('language=')&&!String(url).includes('path_prefix='))).toBe(true)

    fireEvent.click(screen.getByRole('button', { name: 'Open file in Code Explorer' }))
    expect(open).toHaveBeenCalledWith('repo-1', 'app/main.py')
    fireEvent.click(screen.getByRole('button', { name: 'Open import lines 1' }))
    expect(open).toHaveBeenCalledWith('repo-1', 'app/main.py', 1)
  })
  it('aborts a pending graph request when the view unmounts', async () => {
    let signal: AbortSignal | null | undefined
    const pending = createDeferred<Response>()
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/api/v1/repositories')
        return jsonResponse([{ id: 'repo-1', full_name: 'org/sample-py', status: 'ready' }])
      signal = init?.signal
      return pending.promise
    })
    const view = render(<DependencyGraphPanel initialRepoId="repo-1" initialView="graph" />)
    await waitFor(() => expect(signal).toBeTruthy())
    view.unmount()
    expect(signal?.aborted).toBe(true)
    pending.resolve(jsonResponse(sampleGraphPayload()))
  })
})

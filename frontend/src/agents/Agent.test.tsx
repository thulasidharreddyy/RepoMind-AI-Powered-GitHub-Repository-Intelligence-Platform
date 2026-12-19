import { afterEach, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import AgentWorkflowPanel from '../components/AgentWorkflowPanel'
import { DocumentView } from './DocumentView'
const repo = { id: 'r', full_name: 'acme/atlas', status: 'ready', embedding_status: 'ready' }
const json = (v: unknown) => new Response(JSON.stringify(v))
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})
it('runs the documentation preset and renders the returned draft with the evidence caveat', async () => {
  const fetcher = vi.fn(async (url: RequestInfo | URL) =>
    String(url).endsWith('/repositories')
      ? json([repo])
      : String(url).endsWith('/stream')
        ? new Response(
            'event: done\ndata: ' +
              JSON.stringify({
                status: 'completed',
                answer: '# Module guide\n- Start here',
                routed_agent: 'documentation',
                sources: [],
                steps: [],
                findings: [],
                grounded: false,
              }) +
              '\n\n',
          )
        : json([]),
  )
  vi.stubGlobal('fetch', fetcher)
  render(<AgentWorkflowPanel initialRepoId="r" initialMode="documentation" />)
  await waitFor(() =>
    expect((screen.getByLabelText('Target Repository') as HTMLSelectElement).value).toBe('r'),
  )
  fireEvent.change(screen.getByLabelText('Agent analysis request'), {
    target: { value: 'Draft module docs' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Run Agent' }))
  await screen.findByRole('heading', { name: 'Module guide' })
  expect(screen.getByText(/Python redirect findings/)).toBeTruthy()
  expect(screen.getByText('Execution · completed')).toBeTruthy()
  expect(screen.getByText('Copy documentation')).toBeTruthy()
  const sent = fetcher.mock.calls.find(([url]) => String(url).endsWith('/stream'))
  expect(sent).toBeTruthy()
})
it('reports a truncated execution as interrupted', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: RequestInfo | URL) =>
      String(url).endsWith('/repositories')
        ? json([repo])
        : String(url).endsWith('/stream')
          ? new Response('event: token\r\ndata: {"token":"Partial"}\r\n\r\n')
          : json([]),
    ),
  )
  render(<AgentWorkflowPanel />)
  await waitFor(() =>
    expect((screen.getByLabelText('Target Repository') as HTMLSelectElement).value).toBe('r'),
  )
  fireEvent.change(screen.getByLabelText('Agent analysis request'), {
    target: { value: 'Review code' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Run Agent' }))
  await screen.findByText('Execution · interrupted')
  expect(screen.getByText(/Review run history before/)).toBeTruthy()
})
it('renders documentation as escaped text and highlights fenced source', () => {
  const view = render(
    <DocumentView
      text={'# Guide\n<script>alert(1)</script>\n```python\ndef run():\n    return 1\n```'}
    />,
  )
  expect(view.container.querySelector('script')).toBeNull()
  expect(view.container.querySelector('.token.keyword')?.textContent).toBe('def')
})

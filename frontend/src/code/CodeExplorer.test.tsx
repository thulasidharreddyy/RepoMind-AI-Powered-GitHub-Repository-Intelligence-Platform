import { afterEach, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, cleanup } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { setAuthSession, clearAuthSession } from '../utils/authStorage'
import CodeExplorer from './CodeExplorer'
import { CodePreview } from './CodePreview'
const reply = (x: unknown) => new Response(JSON.stringify(x))
afterEach(() => {
  cleanup()
  clearAuthSession()
  vi.unstubAllGlobals()
})
function mount() {
  const session = setAuthSession({
    accessToken: 'test',
    refreshToken: 'test',
    expiresIn: 1800,
    user: { id: 'u', email: 'u@example.com', is_active: true, created_at: '2026-01-01' },
  })
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={['/repositories/r/code']}>
        <Routes>
          <Route path="/repositories/:repoId/code" element={<CodeExplorer session={session} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}
it('collapses directories and safely opens encoded paths', async () => {
  const fetcher = vi.fn(async (path: string) =>
    reply(
      path.endsWith('/tree')
        ? { full_name: 'acme/atlas', files: [{ path: 'src/a #?.py', is_binary: false }] }
        : { path: 'src/a #?.py', is_binary: false, content: 'def run():\n    return "<script>"' },
    ),
  )
  vi.stubGlobal('fetch', fetcher)
  mount()
  fireEvent.click(await screen.findByRole('button', { name: 'src' }))
  fireEvent.click(screen.getByRole('button', { name: 'a #?.py' }))
  await screen.findByText('def', { selector: '.token' })
  expect(fetcher.mock.calls.some(([p]) => p.endsWith('src/a%20%23%3F.py'))).toBe(true)
  expect(document.querySelector('.code-preview script')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'src' }))
  expect(screen.queryByRole('button', { name: 'a #?.py' })).toBeNull()
})
it('opens semantic references at their lines and preserves provenance', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (path: string) =>
      reply(
        path.endsWith('/tree')
          ? { files: [], full_name: 'acme/atlas' }
          : path.endsWith('/retrieve')
            ? {
                repository_id: 'r',
                sources: [
                  {
                    file_path: 'main.ts',
                    start_line: 2,
                    end_line: 3,
                    rank: 1,
                    included_in_prompt: null,
                    cited_in_answer: false,
                  },
                ],
              }
            : { is_binary: false, content: 'const x=1\nfunction run() {}\nrun()' },
      ),
    ),
  )
  mount()
  fireEvent.change(screen.getByLabelText('Search code by meaning'), { target: { value: 'entry' } })
  fireEvent.submit(screen.getByLabelText('Search code by meaning').closest('form')!)
  fireEvent.click(await screen.findByRole('button', { name: /main.ts:2/ }))
  await screen.findByText(/Included in prompt: unknown/)
  expect(document.querySelector('.line-selected')?.textContent).toBe('2')
})
it('handles binary content without highlighting', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (path: string) =>
      reply(
        path.endsWith('/tree')
          ? { files: [{ path: 'image.bin', is_binary: true }] }
          : { is_binary: true, content: null },
      ),
    ),
  )
  mount()
  fireEvent.click(await screen.findByRole('button', { name: /image.bin/ }))
  await screen.findByText(/is a binary file/)
  expect(document.querySelector('.code-preview')).toBeNull()
})
it('bounds rendered source lines and supports line navigation across pages', () => {
  render(
    <CodePreview
      path="file.py"
      content={Array.from({ length: 1200 }, (_, i) => 'print(' + i + ')').join('\n')}
      line={850}
    />,
  )
  expect(document.querySelectorAll('.line-gutter>div').length).toBe(400)
  expect(document.querySelector('.line-selected')?.textContent).toBe('850')
  fireEvent.click(screen.getByText('Previous lines'))
  expect(document.querySelector('.line-gutter>div')?.textContent).toBe('401')
})

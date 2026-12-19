import { afterEach, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, cleanup, act } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Dashboard, Connect, Overview } from './Pages'
import { request } from './api'
import { setAuthSession, clearAuthSession } from '../utils/authStorage'
const repo = {
  id: 'repo-1',
  owner: 'acme',
  name: 'atlas',
  full_name: 'acme/atlas',
  default_branch: 'main',
  status: 'ready',
  embedding_status: 'ready',
  total_files: 25,
  processed_files: 25,
  embedded_units_count: 42,
  stars_count: 10,
  forks_count: 2,
  open_issues_count: 3,
  size_kb: 100,
  created_at: '2026-01-01',
  updated_at: '2026-01-02',
  is_private: false,
  language: 'TypeScript',
}
const session = () =>
  setAuthSession({
    expiresIn: 1800,
    accessToken: 'fixture',
    refreshToken: 'fixture-refresh',
    user: { id: 'a', email: 'a@example.com', is_active: true, created_at: '2026-01-01' },
  })
const res = (value: unknown, status = 200) =>
  new Response(status === 204 ? null : JSON.stringify(value), { status })
afterEach(() => {
  cleanup()
  clearAuthSession()
  vi.unstubAllGlobals()
})
function mount(page: 'dashboard' | 'connect' | 'overview') {
  const s = session(),
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[page === 'overview' ? '/repositories/repo-1' : '/' + page]}>
        <Routes>
          <Route path="/dashboard" element={<Dashboard session={s} />} />
          <Route path="/connect" element={<Connect session={s} />} />
          <Route path="/repositories/:repoId" element={<Overview session={s} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return s
}
it('loads owned repositories and recovers from an empty filter', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => res([repo])),
  )
  mount('dashboard')
  await screen.findByText('atlas', { selector: '.repository-row strong' })
  fireEvent.change(screen.getByLabelText('Filter repositories'), { target: { value: 'missing' } })
  expect(screen.getByText('No matching repositories')).toBeTruthy()
  fireEvent.click(screen.getByText('Clear filter'))
  expect(screen.getByText('atlas', { selector: '.repository-row strong' })).toBeTruthy()
})
it('clears the token, blocks duplicate submissions and opens the returned repository', async () => {
  let finish!: (r: Response) => void
  const pending = new Promise<Response>((r) => {
    finish = r
  })
  const fetcher = vi.fn(async (path: string) => (path.endsWith('/connect') ? pending : res(repo)))
  vi.stubGlobal('fetch', fetcher)
  mount('connect')
  fireEvent.change(screen.getByLabelText('GitHub repository URL'), {
    target: { value: 'https://github.com/acme/atlas' },
  })
  fireEvent.change(screen.getByLabelText(/Personal access token/), {
    target: { value: 'secret-fixture' },
  })
  fireEvent.submit(screen.getByLabelText('GitHub repository URL').closest('form')!)
  fireEvent.submit(screen.getByLabelText('GitHub repository URL').closest('form')!)
  expect((screen.getByLabelText(/Personal access token/) as HTMLInputElement).value).toBe('')
  expect(fetcher).toHaveBeenCalledTimes(1)
  await act(async () => {
    finish(res(repo))
    await pending
  })
  await screen.findByRole('heading', { name: 'acme/atlas' })
})
it('shows safe connection failures without exposing echoed credentials', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => res({ detail: 'secret-fixture' }, 409)),
  )
  mount('connect')
  fireEvent.change(screen.getByLabelText('GitHub repository URL'), {
    target: { value: 'https://github.com/acme/atlas' },
  })
  fireEvent.submit(screen.getByLabelText('GitHub repository URL').closest('form')!)
  expect((await screen.findByRole('alert')).textContent).toContain('already connected or busy')
  expect(screen.queryByText('secret-fixture')).toBeNull()
})
it('requires confirmation before disconnect and returns to the empty dashboard', async () => {
  const fetcher = vi.fn(async (path: string, init: RequestInit) =>
    init?.method === 'DELETE' ? res(null, 204) : res(path.endsWith('/repositories') ? [] : repo),
  )
  vi.stubGlobal('fetch', fetcher)
  mount('overview')
  await screen.findByRole('heading', { name: 'acme/atlas' })
  fireEvent.click(screen.getByText('Disconnect', { exact: true }))
  expect(fetcher.mock.calls.some(([, init]) => init?.method === 'DELETE')).toBe(false)
  fireEvent.click(screen.getByText('Confirm disconnect'))
  await screen.findByText('Your workspace starts with a repository')
})
it('discards late repository responses after the account changes', async () => {
  const s = session()
  let finish!: (r: Response) => void
  vi.stubGlobal(
    'fetch',
    vi.fn(
      () =>
        new Promise<Response>((r) => {
          finish = r
        }),
    ),
  )
  const pending = request(s, 'repositories', new AbortController().signal)
  session()
  finish(res([repo]))
  await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
})

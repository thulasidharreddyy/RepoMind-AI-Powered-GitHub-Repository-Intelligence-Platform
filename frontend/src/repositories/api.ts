import { useLayoutEffect, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { authFetch } from '../utils/authFetch'
import { current, type Identity } from '../utils/useSession'

export interface Repository {
  id: string
  owner: string
  name: string
  full_name: string
  description?: string
  default_branch: string
  is_private: boolean
  language: string | null
  stars_count: number
  forks_count: number
  open_issues_count: number
  size_kb: number
  status: string
  embedding_status: string
  total_files: number
  processed_files: number
  embedded_units_count: number
  created_at: string
  updated_at: string
  last_commit_sha?: string
  last_commit_message?: string
  deletion_requested_at?: string | null
}
export const busy = (r: Repository) =>
  ['connected', 'fetching_tree', 'fetching_files', 'parsing', 'analyzing', 'deleting'].includes(
    r.status,
  ) || r.embedding_status === 'embedding'
export async function request<T>(
  session: Identity,
  path: string,
  signal: AbortSignal,
  init: RequestInit = {},
): Promise<T> {
  const check = () => {
    if (signal.aborted || !current(session)) throw new DOMException('Session changed', 'AbortError')
  }
  check()
  const res = await authFetch('/api/v1/' + path, { ...init, signal })
  check()
  if (!res.ok) {
    // Do not render backend payloads that may echo tokens or private URLs.
    const message: Record<number, string> = {
      400: 'Check the repository URL, access permission and readiness.',
      401: 'Your session has expired. Sign in again.',
      403: 'Access denied. Check your repository permissions.',
      404: 'Repository unavailable or no longer accessible.',
      409: 'Repository already connected or busy. Refresh its status before retrying.',
      422: 'Enter a valid GitHub repository URL.',
    }
    throw new Error(
      message[res.status] || 'The service could not complete this request. Please retry.',
    )
  }
  if (res.status === 204) return undefined as T
  const data = await res.json()
  check()
  return data
}
export function useLifetime() {
  const ref = useRef<AbortController>(new AbortController())
  useLayoutEffect(() => {
    if (ref.current.signal.aborted) ref.current = new AbortController()
    return () => ref.current.abort()
  }, [])
  return ref
}
export function useRepositories(session: Identity) {
  return useQuery({
    queryKey: ['repositories'],
    queryFn: ({ signal }) => request<Repository[]>(session, 'repositories', signal),
    refetchInterval: (q) => (!q.state.error && q.state.data?.some(busy) ? 2500 : false),
  })
}
export function repoPath(id: string) {
  return '/repositories/' + encodeURIComponent(id)
}

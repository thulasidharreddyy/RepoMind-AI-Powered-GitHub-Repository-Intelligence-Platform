import { useMemo, useState } from 'react'
import { Link, useLocation, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ChevronRight, ChevronDown, Folder, FileCode2, Search } from 'lucide-react'
import { request, repoPath, useLifetime } from '../repositories/api'
import { current, type Identity } from '../utils/useSession'
import { CodePreview } from './CodePreview'
import './code.css'
interface File {
  path: string
  is_binary: boolean
  is_ignored: boolean
}
interface Tree {
  repository_id: string
  full_name: string
  files: File[]
}
interface Source {
  file_path: string
  start_line: number
  end_line: number
  snippet?: string
  rank: number
  language?: string
  unit_type?: string
  symbol_name?: string
  similarity_score?: number
  cited_in_answer?: boolean
  included_in_prompt?: boolean | null
}
interface Result {
  repository_id: string
  sources: Source[]
}
interface Content {
  path: string
  is_binary: boolean
  content: string | null
}
interface Node {
  name: string
  path: string
  file?: File
  children: Map<string, Node>
}
const safePath = (p: string) =>
  !!p &&
  !p.startsWith('/') &&
  !p.includes('\\') &&
  !p.split('/').some((x) => !x || x === '.' || x === '..') &&
  !p.includes(':') &&
  !Array.from(p).some((c) => c.charCodeAt(0) < 32)
function makeTree(files: File[]) {
  const root: Node = { name: '', path: '', children: new Map() }
  for (const f of files) {
    if (!safePath(f.path)) continue
    let n = root
    const bits = f.path.split('/')
    bits.forEach((name, i) => {
      let next = n.children.get(name)
      if (!next) {
        next = { name, path: bits.slice(0, i + 1).join('/'), children: new Map() }
        n.children.set(name, next)
      }
      n = next
      if (i === bits.length - 1) n.file = f
    })
  }
  return root
}
export default function CodeExplorer({ session }: { session: Identity }) {
  const { repoId = '' } = useParams(),
    { state } = useLocation()
  const incoming = state?.source as Source | undefined
  const [selected, select] = useState<{ path: string; line: number; end: number } | null>(() =>
    incoming && safePath(incoming.file_path)
      ? { path: incoming.file_path, line: incoming.start_line, end: incoming.end_line }
      : null,
  )
  const [expanded, expand] = useState<Set<string>>(new Set())
  const [filter, setFilter] = useState(''),
    [query, setQuery] = useState(''),
    [results, setResults] = useState<Source[] | null>(null),
    [searching, wait] = useState(false),
    [error, fail] = useState(''),
    [reference, setReference] = useState<Source | undefined>(incoming)
  const [language, setLanguage] = useState(''),
    [unit, setUnit] = useState('')
  const life = useLifetime()
  const base = 'repositories/' + encodeURIComponent(repoId)
  const tree = useQuery({
    queryKey: ['repositories', repoId, 'tree'],
    gcTime: 0,
    queryFn: ({ signal }) => request<Tree>(session, base + '/tree', signal),
  })
  const root = useMemo(() => makeTree(tree.data?.files || []), [tree.data])
  const [limit, setLimit] = useState(300)
  const rows = useMemo(() => {
    const list: { node: Node; depth: number }[] = []
    function visit(n: Node, depth: number) {
      for (const node of [...n.children.values()].sort(
        (a, b) => Number(!!a.file) - Number(!!b.file) || a.name.localeCompare(b.name),
      )) {
        list.push({ node, depth })
        if (!node.file && expanded.has(node.path)) visit(node, depth + 1)
      }
    }
    if (filter) {
      for (const f of tree.data?.files || [])
        if (safePath(f.path) && f.path.toLowerCase().includes(filter.toLowerCase()))
          list.push({
            node: { name: f.path, path: f.path, file: f, children: new Map() },
            depth: 0,
          })
    } else visit(root, 0)
    return list
  }, [root, expanded, filter, tree.data])
  const file = useQuery({
    queryKey: ['repositories', repoId, 'file', selected?.path],
    enabled: !!selected,
    gcTime: 0,
    queryFn: ({ signal }) =>
      request<Content>(
        session,
        base + '/files/' + selected!.path.split('/').map(encodeURIComponent).join('/'),
        signal,
      ),
  })
  const symbols = useQuery({
    queryKey: ['repositories', repoId, 'symbols', selected?.path, unit],
    enabled: !!selected,
    gcTime: 0,
    queryFn: ({ signal }) =>
      request<{
        items: { id: string; name: string; start_line: number; end_line: number }[]
        total: number
      }>(
        session,
        base +
          '/code-units?' +
          new URLSearchParams({
            file_path: selected!.path,
            limit: '200',
            ...(unit ? { unit_type: unit } : {}),
          }),
        signal,
      ),
  })
  async function search(e: React.FormEvent) {
    e.preventDefault()
    if (searching || !query.trim()) return
    wait(true)
    fail('')
    setResults(null)
    try {
      const data = await request<Result>(session, 'chat/retrieve', life.current.signal, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          repository_id: repoId,
          query: query.trim(),
          top_k: 20,
          language: language || null,
          unit_type: unit || null,
        }),
      })
      if (current(session) && !life.current.signal.aborted) {
        if (data.repository_id !== repoId)
          throw new Error('Search returned an unexpected repository.')
        setResults(data.sources)
      }
    } catch (e) {
      if (current(session) && !life.current.signal.aborted)
        fail(e instanceof Error ? e.message : 'Search failed')
    } finally {
      if (!life.current.signal.aborted) wait(false)
    }
  }
  function open(path: string, line = 1, end = line, source?: Source) {
    if (!safePath(path)) return
    select({ path, line: Math.max(1, line), end: Math.max(line, end) })
    setReference(source)
  }
  return (
    <div className="explorer-page">
      <Link to={repoPath(repoId)}>← Repository overview</Link>
      <h1>Code Explorer</h1>
      <p className="explorer-repo">{tree.data?.full_name}</p>
      <form className="semantic-search" onSubmit={search}>
        <label htmlFor="semantic-query">Search code by meaning</label>
        <div>
          <input
            id="semantic-query"
            maxLength={4000}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="How does authentication work?"
          />
          <button className="action" disabled={searching || !query.trim()}>
            <Search size={16} />
            {searching ? 'Searching…' : 'Search'}
          </button>
        </div>
        <div>
          <label>
            Language
            <select value={language} onChange={(e) => setLanguage(e.target.value)}>
              <option value="">All languages</option>
              {['python', 'javascript', 'typescript', 'java', 'go', 'c', 'cpp'].map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          </label>
          <label>
            Code unit
            <select value={unit} onChange={(e) => setUnit(e.target.value)}>
              <option value="">All units</option>
              {['function', 'class', 'method', 'import', 'docstring'].map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          </label>
        </div>
        <small>
          Semantic retrieval uses the repository’s existing embeddings. Results are limited to 20
          references.
        </small>
      </form>
      {searching && <p role="status">Retrieving code references…</p>}
      {error && <p role="alert">{error}</p>}
      {results && (
        <section className="search-results" aria-label="Search results">
          <h2>{results.length} source references</h2>
          {!results.length && (
            <p>
              No matching indexed code. Try another query or check embedding readiness in the
              overview.
            </p>
          )}
          {results.map((s, i) => (
            <button
              key={i}
              disabled={!safePath(s.file_path)}
              onClick={() => open(s.file_path, s.start_line, s.end_line, s)}
            >
              <strong>
                {s.file_path}:{s.start_line}–{s.end_line}
              </strong>
              <span>
                {s.symbol_name || s.unit_type} · rank {s.rank}
              </span>
              <p>{s.snippet?.slice(0, 350)}</p>
            </button>
          ))}
        </section>
      )}
      <div className="explorer-split">
        <section className="file-browser" aria-label="Repository files">
          <label htmlFor="file-filter">Find a file</label>
          <input
            id="file-filter"
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value)
              setLimit(300)
            }}
            placeholder="Filter paths"
          />
          {tree.isPending ? (
            <p role="status">Loading file structure…</p>
          ) : tree.isError ? (
            <div role="alert">
              <p>{tree.error.message}</p>
              <button onClick={() => tree.refetch()}>Retry file structure</button>
            </div>
          ) : !rows.length ? (
            <p>No files found.</p>
          ) : (
            <>
              <ul>
                {rows.slice(0, limit).map(({ node, depth }) => (
                  <li key={node.path}>
                    <button
                      style={{ paddingLeft: 12 + Math.min(depth, 12) * 14 }}
                      aria-expanded={node.file ? undefined : expanded.has(node.path)}
                      aria-pressed={node.file ? selected?.path === node.path : undefined}
                      title={node.path}
                      onClick={() => {
                        if (node.file) open(node.path)
                        else
                          expand((old) => {
                            const s = new Set(old)
                            if (s.has(node.path)) s.delete(node.path)
                            else s.add(node.path)
                            return s
                          })
                      }}
                    >
                      {node.file ? (
                        <FileCode2 size={16} />
                      ) : (
                        <>
                          {expanded.has(node.path) ? (
                            <ChevronDown size={14} />
                          ) : (
                            <ChevronRight size={14} />
                          )}
                          <Folder size={16} />
                        </>
                      )}
                      <span>{node.name}</span>
                      {node.file?.is_binary && <small>binary</small>}
                    </button>
                  </li>
                ))}
              </ul>
              {rows.length > limit && (
                <button onClick={() => setLimit(limit + 300)}>Show 300 more entries</button>
              )}
            </>
          )}
        </section>
        <section className="source-pane" aria-label="Selected source">
          {selected && (
            <details className="source-reference">
              <summary>Parsed symbols in this file</summary>
              {symbols.isPending ? (
                <p role="status">Loading symbols…</p>
              ) : symbols.isError ? (
                <p>Symbols unavailable. File browsing remains available.</p>
              ) : (
                <>
                  {!symbols.data?.items?.length && <p>No parsed symbols available.</p>}
                  {symbols.data?.items?.map((s) => (
                    <button
                      className="symbol-link"
                      key={s.id}
                      onClick={() => open(selected.path, s.start_line, s.end_line)}
                    >
                      {s.name || 'Code unit'} · {s.start_line}–{s.end_line}
                    </button>
                  ))}
                  {symbols.data?.total && symbols.data.total > 200 ? (
                    <p>Showing the first 200 symbols.</p>
                  ) : null}
                </>
              )}
            </details>
          )}
          {!selected ? (
            <p>Select a file to inspect its source.</p>
          ) : file.isPending ? (
            <p role="status">Loading {selected.path}…</p>
          ) : file.isError ? (
            <div role="alert">
              <p>{file.error.message}</p>
              <button onClick={() => file.refetch()}>Retry file</button>
            </div>
          ) : file.data?.is_binary ? (
            <p>{selected.path} is a binary file and cannot be displayed as source.</p>
          ) : file.data?.content == null ? (
            <p>Source content is unavailable for {selected.path}.</p>
          ) : (
            <>
              {reference && (
                <div className="source-reference">
                  <strong>
                    Source reference · {reference.file_path}:{reference.start_line}–
                    {reference.end_line}
                  </strong>
                  <p>
                    {reference.rank == null ? 'Source location' : 'Rank ' + reference.rank} ·{' '}
                    {reference.language || 'Unknown language'} · {reference.unit_type || 'Code'}
                  </p>
                  <p>
                    Cited in answer: {reference.cited_in_answer ? 'yes' : 'no'} · Included in
                    prompt:{' '}
                    {reference.included_in_prompt == null
                      ? 'unknown'
                      : reference.included_in_prompt
                        ? 'yes'
                        : 'no'}
                  </p>
                </div>
              )}
              {file.data.content === '' ? (
                <p>This file is empty.</p>
              ) : (
                <CodePreview
                  key={selected.path}
                  path={selected.path}
                  content={file.data.content}
                  line={selected.line}
                  end={selected.end}
                />
              )}
            </>
          )}
        </section>
      </div>
    </div>
  )
}

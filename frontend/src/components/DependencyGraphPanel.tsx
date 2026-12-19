import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Background,
  Controls,
  MarkerType,
  MiniMap,
  ReactFlow,
  type Edge,
  type Node,
} from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import {
  AlertCircle,
  ArrowDownLeft,
  ArrowLeft,
  ArrowUpRight,
  GitFork,
  RefreshCw,
  Workflow,
  AlertTriangle,
} from 'lucide-react'
import Button from '@/components/ui/Button'
import MermaidDiagramView from '@/components/MermaidDiagramView'
import { current, type Identity } from '../utils/useSession'
import '../visualization/visualization.css'
import { authFetch } from '@/utils/authFetch'

interface RepositorySummary {
  id: string
  full_name: string
  status: string
  default_branch?: string
}

export interface GraphNodePayload {
  id: string
  label: string
  file_path: string | null
  node_type: 'file' | 'external_module' | 'unresolved_module' | string
  language: string | null
  metadata: {
    directory?: string
    parse_status?: string
    size_bytes?: number
    unit_counts?: Record<string, number>
    in_degree?: number
    out_degree?: number
    unresolved_imports_count?: number
    external_imports_count?: number
    in_cycle?: boolean
    module_name?: string
    resolution_note?: string | null
  }
}

export interface GraphEdgePayload {
  id: string
  source: string
  target: string
  relationship_type: 'imports_file' | 'imports_module' | 'unresolved_import' | string
  resolved: boolean
  metadata: {
    import_count?: number
    specifiers?: string[]
    line_numbers?: number[]
    symbols?: string[]
    is_relative?: boolean
    resolution_notes?: string[]
    is_cyclic?: boolean
  }
}

export interface DependencyGraphResponse {
  repository_id: string
  full_name: string
  status: string
  default_branch: string
  supported_languages: string[]
  limitations: string[]
  nodes: GraphNodePayload[]
  edges: GraphEdgePayload[]
  stats: {
    total_files_considered: number
    total_nodes: number
    total_edges: number
    displayed_nodes: number
    displayed_edges: number
    internal_file_nodes: number
    external_module_nodes: number
    unresolved_module_nodes: number
    internal_edges: number
    external_edges: number
    unresolved_edges: number
    cycle_groups_count: number
    cyclic_nodes_count: number
    cyclic_edges_count: number
    languages: Record<string, number>
    truncated: boolean
  }
  mermaid_diagram: string | null
  mermaid_truncated: boolean
  mermaid_warning: string | null
  empty_reason: string | null
}

interface DependencyGraphPanelProps {
  session?: Identity
  initialView?: 'both' | 'graph' | 'mermaid'
  onOpenSource?: (repoId: string, path: string, line?: number) => void
  initialRepoId?: string | null
  selectionNonce?: number
  onNavigateToRepository?: (repoId: string) => void
}

/**
 * Compute deterministic layered/grid positions without recursion or mutation,
 * remaining safe cleanly even for cyclic graphs.
 */
function buildReactFlowElements(
  nodes: GraphNodePayload[],
  edges: GraphEdgePayload[],
  selectedNodeId: string | null,
): { flowNodes: Node[]; flowEdges: Edge[] } {
  const inDegree = new Map<string, number>()
  const outgoing = new Map<string, string[]>()
  for (const n of nodes) {
    inDegree.set(n.id, 0)
    outgoing.set(n.id, [])
  }
  for (const e of edges) {
    if (!inDegree.has(e.source) || !inDegree.has(e.target)) continue
    inDegree.set(e.target, (inDegree.get(e.target) ?? 0) + 1)
    outgoing.get(e.source)!.push(e.target)
  }

  // BFS column assignment bounded cleanly with visited set (handles cycles safely)
  const depth = new Map<string, number>()
  const queue: string[] = []
  for (const n of nodes) {
    if (n.node_type === 'file' && (inDegree.get(n.id) ?? 0) === 0) {
      depth.set(n.id, 0)
      queue.push(n.id)
    }
  }
  let head = 0
  while (head < queue.length) {
    const cur = queue[head++]
    const curDepth = depth.get(cur) ?? 0
    for (const nxt of outgoing.get(cur) ?? []) {
      if (!depth.has(nxt)) {
        depth.set(nxt, Math.min(curDepth + 1, 6))
        queue.push(nxt)
      }
    }
  }

  const columns = new Map<number, GraphNodePayload[]>()
  for (const n of nodes) {
    let col = depth.get(n.id)
    if (col === undefined) {
      col = n.node_type === 'file' ? 1 : 4
    }
    const bucket = columns.get(col) ?? []
    bucket.push(n)
    columns.set(col, bucket)
  }

  const MAX_PER_COLUMN = 10
  const flowNodes: Node[] = []
  const sortedCols = Array.from(columns.keys()).sort((a, b) => a - b)
  let xSlot = 0
  for (const colKey of sortedCols) {
    const bucket = columns.get(colKey) ?? []
    bucket.sort((a, b) => (a.file_path ?? a.label).localeCompare(b.file_path ?? b.label))
    for (let i = 0; i < bucket.length; i++) {
      const n = bucket[i]
      const subCol = Math.floor(i / MAX_PER_COLUMN)
      const row = i % MAX_PER_COLUMN
      const isSelected = n.id === selectedNodeId
      const isCycle = Boolean(n.metadata?.in_cycle)

      let borderColor = 'var(--signal)'

      if (n.node_type === 'unresolved_module') {
        borderColor = '#e11d48'
      } else if (n.node_type === 'external_module') {
        borderColor = '#64748b'
      } else if (isCycle) {
        borderColor = '#d97706'
      }
      if (isSelected) {
        borderColor = 'var(--accent)'
      }

      flowNodes.push({
        id: n.id,
        position: { x: (xSlot + subCol) * 260, y: row * 92 },
        data: {
          label: n.file_path ?? n.label,
          node_type: n.node_type,
        },
        style: {
          width: 220,
          padding: '8px 10px',
          borderRadius: 8,
          fontSize: 12,
          fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
          border: `${isSelected ? 2 : 1.5}px ${n.node_type === 'file' ? 'solid' : 'dashed'} ${borderColor}`,
          background: 'var(--panel)',
          color: 'var(--ink)',
          boxShadow: isSelected ? '0 0 0 2px rgba(37, 99, 235, 0.25)' : 'none',
        },
      })
    }
    xSlot += Math.max(1, Math.ceil(bucket.length / MAX_PER_COLUMN))
  }

  const flowEdges: Edge[] = edges.map((e) => {
    const isUnresolved = e.relationship_type === 'unresolved_import'
    const isExternal = e.relationship_type === 'imports_module'
    const isCyclic = Boolean(e.metadata?.is_cyclic)
    const stroke = isUnresolved
      ? '#e11d48'
      : isCyclic
        ? '#d97706'
        : isExternal
          ? '#94a3b8'
          : '#168e91'

    return {
      id: e.id,
      source: e.source,
      target: e.target,
      animated: false,
      label:
        (e.metadata?.import_count ?? 1) > 1
          ? `x${e.metadata.import_count}`
          : isUnresolved
            ? 'unresolved'
            : undefined,
      style: {
        stroke,
        strokeWidth: isCyclic ? 2 : 1.4,
        strokeDasharray: isUnresolved ? '5 4' : isExternal ? '2 3' : undefined,
      },
      markerEnd: {
        type: MarkerType.ArrowClosed,
        color: stroke,
        width: 14,
        height: 14,
      },
    }
  })

  return { flowNodes, flowEdges }
}

export const DependencyGraphPanel: React.FC<DependencyGraphPanelProps> = ({
  initialRepoId = null,
  selectionNonce = 0,
  onNavigateToRepository,
  session,
  initialView = 'both',
  onOpenSource,
}) => {
  const [repos, setRepos] = useState<RepositorySummary[]>([])
  const [selectedRepoId, setSelectedRepoId] = useState<string>(initialRepoId || '')
  const [languageFilter, setLanguageFilter] = useState<string>('')
  const [pathPrefixFilter, setPathPrefixFilter] = useState<string>('')
  const [appliedPathPrefix, setAppliedPathPrefix] = useState<string>('')
  const [includeExternal, setIncludeExternal] = useState<boolean>(true)
  const [viewMode, setViewMode] = useState<'both' | 'graph' | 'mermaid'>(initialView)

  const [graphData, setGraphData] = useState<DependencyGraphResponse | null>(null)
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null)
  const [loading, setLoading] = useState<boolean>(false)
  const [error, setError] = useState<string | null>(null)

  const requestSeqRef = useRef(0)
  const graphAbortRef = useRef<AbortController | null>(null)
  const reposAbortRef = useRef<AbortController | null>(null)
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      graphAbortRef.current?.abort()
      reposAbortRef.current?.abort()
    }
  }, [])
  const valid = useCallback(() => mounted.current && (!session || current(session)), [session])

  const loadRepositories = useCallback(async () => {
    if (!valid()) return
    reposAbortRef.current?.abort()
    const controller = new AbortController()
    reposAbortRef.current = controller
    try {
      const resp = await authFetch('/api/v1/repositories', { signal: controller.signal })
      if (!resp.ok) throw new Error('Repositories unavailable. Refresh to retry.')
      const data: RepositorySummary[] = await resp.json()
      if (controller.signal.aborted || !valid()) return
      setRepos(data)
      setSelectedRepoId((current) => {
        if (current && data.some((r) => r.id === current)) return current
        if (initialRepoId) return initialRepoId
        const firstReady = data.find((r) => r.status === 'ready') ?? data[0]
        return firstReady ? firstReady.id : ''
      })
    } catch {
      if (valid() && !controller.signal.aborted)
        setError('Repositories unavailable. Refresh to retry.')
    }
  }, [valid, initialRepoId])

  useEffect(() => {
    loadRepositories()
  }, [loadRepositories])

  useEffect(() => {
    if (initialRepoId) {
      setSelectedRepoId(initialRepoId)
    }
  }, [initialRepoId, selectionNonce])

  const fetchDependencyGraph = useCallback(
    async (
      repoId: string,
      opts: { includeExternal: boolean; language: string; pathPrefix: string },
    ) => {
      if (!repoId) {
        setGraphData(null)
        setSelectedNodeId(null)
        return
      }
      if (!valid()) return
      graphAbortRef.current?.abort()
      const controller = new AbortController()
      graphAbortRef.current = controller
      const seq = ++requestSeqRef.current
      setLoading(true)
      setGraphData(null)
      setError(null)
      try {
        const params = new URLSearchParams()
        params.set('include_external', String(opts.includeExternal))
        if (opts.language.trim()) {
          params.set('language', opts.language.trim())
        }
        if (opts.pathPrefix.trim()) {
          params.set('path_prefix', opts.pathPrefix.trim())
        }
        const resp = await authFetch(
          `/api/v1/repositories/${encodeURIComponent(repoId)}/dependency-graph?${params.toString()}`,
          { signal: controller.signal },
        )
        if (seq !== requestSeqRef.current || controller.signal.aborted || !valid()) return
        if (!resp.ok) {
          const errBody = await resp.json().catch(() => ({}))
          throw new Error(errBody.detail || `Request failed (${resp.status})`)
        }
        const payload: DependencyGraphResponse = await resp.json()
        if (seq !== requestSeqRef.current || controller.signal.aborted || !valid()) return
        if (payload.repository_id !== repoId)
          throw new Error('Graph belongs to an unexpected repository.')
        setGraphData(payload)
        setSelectedNodeId((prev) =>
          prev && payload.nodes.some((n) => n.id === prev) ? prev : (payload.nodes[0]?.id ?? null),
        )
      } catch (err: unknown) {
        if (seq !== requestSeqRef.current || controller.signal.aborted || !valid()) return
        setGraphData(null)
        setSelectedNodeId(null)
        setError(err instanceof Error ? err.message : 'Failed to load dependency graph.')
      } finally {
        if (seq === requestSeqRef.current) {
          setLoading(false)
        }
      }
    },
    [valid],
  )

  useEffect(() => {
    if (!selectedRepoId) {
      setGraphData(null)
      setSelectedNodeId(null)
      setError(null)
      return
    }
    fetchDependencyGraph(selectedRepoId, {
      includeExternal,
      language: languageFilter,
      pathPrefix: appliedPathPrefix,
    })
  }, [selectedRepoId, includeExternal, languageFilter, appliedPathPrefix, fetchDependencyGraph])

  const nodesById = useMemo(() => {
    const map = new Map<string, GraphNodePayload>()
    for (const n of graphData?.nodes ?? []) {
      map.set(n.id, n)
    }
    return map
  }, [graphData])

  const selectedNode = selectedNodeId ? (nodesById.get(selectedNodeId) ?? null) : null

  const incomingEdges = useMemo(
    () => (graphData?.edges ?? []).filter((e) => e.target === selectedNodeId),
    [graphData, selectedNodeId],
  )
  const outgoingEdges = useMemo(
    () => (graphData?.edges ?? []).filter((e) => e.source === selectedNodeId),
    [graphData, selectedNodeId],
  )

  const { flowNodes, flowEdges } = useMemo(
    () => buildReactFlowElements(graphData?.nodes ?? [], graphData?.edges ?? [], null),
    [graphData],
  )

  const selectedFlowNodes = useMemo(
    () => flowNodes.map((n) => ({ ...n, selected: n.id === selectedNodeId })),
    [flowNodes, selectedNodeId],
  )

  const handleApplyFilters = (e: React.FormEvent) => {
    e.preventDefault()
    if (!selectedRepoId) return
    if (appliedPathPrefix !== pathPrefixFilter) {
      setAppliedPathPrefix(pathPrefixFilter)
    } else {
      fetchDependencyGraph(selectedRepoId, {
        includeExternal,
        language: languageFilter,
        pathPrefix: pathPrefixFilter,
      })
    }
  }

  return (
    <section
      id="dependency-graph-panel"
      aria-label="Architecture and Dependency Visualization"
      className="graph-workbench rounded-xl border border-surface-200 dark:border-surface-800 bg-white dark:bg-surface-900 p-6 shadow-sm space-y-5"
    >
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-surface-200 dark:border-surface-800 pb-4">
        <div className="flex items-center gap-2.5">
          <div className="w-8 h-8 rounded-lg bg-brand-50 dark:bg-brand-950/50 text-brand-600 dark:text-brand-400 flex items-center justify-center">
            <GitFork className="w-4 h-4" />
          </div>
          <div>
            <h3 className="text-md font-semibold text-surface-900 dark:text-surface-50">
              Architecture & Dependency Graph
            </h3>
            <p className="text-xs text-surface-500">
              Explore module imports, dependency cycles, and architecture diagrams.
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2">
          {selectedRepoId && onNavigateToRepository && (
            <Button
              type="button"
              variant="outline"
              onClick={() => onNavigateToRepository(selectedRepoId)}
              className="text-xs py-1 px-2.5"
            >
              <ArrowLeft className="w-3.5 h-3.5 mr-1" />
              Back to Repository
            </Button>
          )}
          <Button
            type="button"
            variant="outline"
            onClick={() => {
              loadRepositories()
              if (selectedRepoId) {
                fetchDependencyGraph(selectedRepoId, {
                  includeExternal,
                  language: languageFilter,
                  pathPrefix: appliedPathPrefix,
                })
              }
            }}
            disabled={loading}
            className="text-xs py-1 px-2.5"
          >
            <RefreshCw className="w-3.5 h-3.5 mr-1" />
            Refresh
          </Button>
        </div>
      </div>

      {/* Controls & Filters */}
      <form
        onSubmit={handleApplyFilters}
        className="grid grid-cols-1 md:grid-cols-12 gap-3 items-end"
      >
        <div className="md:col-span-4">
          <label
            htmlFor="dep-graph-repo-select"
            className="block text-xs font-medium text-surface-700 dark:text-surface-300 mb-1"
          >
            Repository
          </label>
          <select
            id="dep-graph-repo-select"
            disabled={Boolean(session && initialRepoId)}
            value={selectedRepoId}
            onChange={(e) => setSelectedRepoId(e.target.value)}
            className="w-full rounded-lg border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-950 px-3 py-1.5 text-xs text-surface-900 dark:text-surface-100"
          >
            <option value="">Select a repository...</option>
            {repos.map((r) => (
              <option key={r.id} value={r.id}>
                {r.full_name} ({r.status})
              </option>
            ))}
          </select>
        </div>

        <div className="md:col-span-2">
          <label
            htmlFor="dep-graph-lang-select"
            className="block text-xs font-medium text-surface-700 dark:text-surface-300 mb-1"
          >
            Language
          </label>
          <select
            id="dep-graph-lang-select"
            value={languageFilter}
            onChange={(e) => setLanguageFilter(e.target.value)}
            className="w-full rounded-lg border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-950 px-2.5 py-1.5 text-xs text-surface-900 dark:text-surface-100"
          >
            <option value="">All languages</option>
            <option value="python">python</option>
            <option value="typescript">typescript</option>
            <option value="javascript">javascript</option>
            <option value="go">go</option>
            <option value="java">java</option>
            <option value="c">c</option>
            <option value="cpp">cpp</option>
          </select>
        </div>

        <div className="md:col-span-3">
          <label
            htmlFor="dep-graph-prefix-input"
            className="block text-xs font-medium text-surface-700 dark:text-surface-300 mb-1"
          >
            Path Prefix
          </label>
          <div className="flex gap-1.5">
            <input
              id="dep-graph-prefix-input"
              type="text"
              placeholder="e.g. app/services"
              value={pathPrefixFilter}
              onChange={(e) => setPathPrefixFilter(e.target.value)}
              className="w-full rounded-lg border border-surface-300 dark:border-surface-700 bg-white dark:bg-surface-950 px-2.5 py-1.5 text-xs text-surface-900 dark:text-surface-100"
            />
            <Button type="submit" variant="outline" className="text-xs py-1 px-2.5 shrink-0">
              Filter
            </Button>
          </div>
        </div>

        <div className="md:col-span-3 flex flex-wrap items-center justify-between gap-2 pb-1">
          <label className="inline-flex items-center gap-1.5 text-xs text-surface-700 dark:text-surface-300 cursor-pointer">
            <input
              type="checkbox"
              checked={includeExternal}
              onChange={(e) => setIncludeExternal(e.target.checked)}
              className="rounded border-surface-300 text-brand-600 focus:ring-brand-500"
            />
            Show external modules
          </label>

          <div className="inline-flex rounded-lg border border-surface-300 dark:border-surface-700 overflow-hidden text-[11px]">
            {(['both', 'graph', 'mermaid'] as const).map((mode) => (
              <button
                key={mode}
                type="button"
                onClick={() => setViewMode(mode)}
                className={`px-2 py-1 capitalize ${
                  viewMode === mode
                    ? 'bg-brand-600 text-white'
                    : 'bg-white dark:bg-surface-950 text-surface-600 dark:text-surface-300 hover:bg-surface-100 dark:hover:bg-surface-800'
                }`}
              >
                {mode === 'both' ? 'Split' : mode === 'graph' ? 'Graph' : 'Mermaid'}
              </button>
            ))}
          </div>
        </div>
      </form>

      {/* States */}
      {!selectedRepoId && (
        <div className="rounded-lg border border-dashed border-surface-300 dark:border-surface-700 p-8 text-center text-xs text-surface-500">
          Connect and analyze a repository to explore its dependency graph.
        </div>
      )}

      {selectedRepoId && loading && (
        <div
          role="status"
          className="rounded-lg border border-surface-200 dark:border-surface-800 bg-surface-50 dark:bg-surface-950 p-8 text-center text-xs text-surface-500"
        >
          Loading dependency graph...
        </div>
      )}

      {!loading && error && (
        <button
          className="graph-source-link"
          onClick={() => {
            void loadRepositories()
            if (selectedRepoId)
              void fetchDependencyGraph(selectedRepoId, {
                includeExternal,
                language: languageFilter,
                pathPrefix: appliedPathPrefix,
              })
          }}
        >
          Retry graph
        </button>
      )}
      {!loading && error && (
        <div
          role="alert"
          className="rounded-lg border border-red-200 dark:border-red-800 bg-red-50 dark:bg-red-950/30 p-4 text-xs text-red-700 dark:text-red-300 flex items-start gap-2"
        >
          <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
          <div>{error}</div>
        </div>
      )}

      {selectedRepoId && !loading && !error && graphData && (
        <div className="space-y-4">
          {/* Stats Bar */}
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-2 text-xs">
            <div className="rounded-lg border border-surface-200 dark:border-surface-800 bg-surface-50 dark:bg-surface-950 px-3 py-2">
              <div className="text-surface-400">Files</div>
              <div className="font-mono font-semibold text-surface-900 dark:text-surface-100">
                {graphData.stats.internal_file_nodes}
              </div>
            </div>
            <div className="rounded-lg border border-surface-200 dark:border-surface-800 bg-surface-50 dark:bg-surface-950 px-3 py-2">
              <div className="text-surface-400">Internal Edges</div>
              <div className="font-mono font-semibold text-brand-600 dark:text-brand-400">
                {graphData.stats.internal_edges}
              </div>
            </div>
            <div className="rounded-lg border border-surface-200 dark:border-surface-800 bg-surface-50 dark:bg-surface-950 px-3 py-2">
              <div className="text-surface-400">External Modules</div>
              <div className="font-mono font-semibold text-surface-700 dark:text-surface-200">
                {graphData.stats.external_module_nodes}
              </div>
            </div>
            <div className="rounded-lg border border-surface-200 dark:border-surface-800 bg-surface-50 dark:bg-surface-950 px-3 py-2">
              <div className="text-surface-400">Unresolved</div>
              <div className="font-mono font-semibold text-rose-600 dark:text-rose-400">
                {graphData.stats.unresolved_edges}
              </div>
            </div>
            <div className="rounded-lg border border-surface-200 dark:border-surface-800 bg-surface-50 dark:bg-surface-950 px-3 py-2">
              <div className="text-surface-400">Cycle Groups</div>
              <div className="font-mono font-semibold text-amber-600 dark:text-amber-400">
                {graphData.stats.cycle_groups_count}
              </div>
            </div>
          </div>

          {graphData.stats.truncated && (
            <div className="rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/30 px-3 py-2 text-xs text-amber-800 dark:text-amber-200 flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 shrink-0" />
              <span>
                Showing {graphData.stats.displayed_nodes} of {graphData.stats.total_nodes} nodes and{' '}
                {graphData.stats.displayed_edges} of {graphData.stats.total_edges} edges. Use
                language or path filters to inspect a focused subset.
              </span>
            </div>
          )}

          {graphData.nodes.length === 0 ? (
            <div
              data-testid="empty-graph-state"
              className="rounded-lg border border-dashed border-surface-300 dark:border-surface-700 p-8 text-center text-xs text-surface-500 space-y-1"
            >
              <Workflow className="w-6 h-6 mx-auto text-surface-400" />
              <p className="font-medium text-surface-700 dark:text-surface-300">
                No dependency graph data available
              </p>
              <p>{graphData.empty_reason ?? 'No parsed files or imports matched.'}</p>
            </div>
          ) : (
            <>
              {(viewMode === 'both' || viewMode === 'graph') && (
                <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
                  {/* Interactive React Flow Canvas */}
                  <div className="lg:col-span-8 rounded-lg border border-surface-200 dark:border-surface-800 overflow-hidden bg-surface-50 dark:bg-surface-950">
                    <div className="h-[440px] w-full" data-testid="react-flow-canvas">
                      <ReactFlow
                        nodes={selectedFlowNodes}
                        edges={flowEdges}
                        onNodeClick={(_evt, node) => setSelectedNodeId(node.id)}
                        fitView
                        nodesDraggable={false}
                        onlyRenderVisibleElements={flowNodes.length > 100}
                        minZoom={0.1}
                        maxZoom={2}
                        aria-label="Repository dependency graph"
                        nodesConnectable={false}
                        proOptions={{ hideAttribution: true }}
                      >
                        <Background />
                        <Controls showInteractive={false} />
                        <MiniMap zoomable pannable />
                      </ReactFlow>
                    </div>
                  </div>

                  {/* Node Details & Dependencies */}
                  <div
                    className="lg:col-span-4 rounded-lg border border-surface-200 dark:border-surface-800 bg-surface-50 dark:bg-surface-950 p-4 space-y-4 max-h-[440px] overflow-y-auto"
                    data-testid="node-details-panel"
                  >
                    {selectedNode ? (
                      <>
                        <div className="space-y-1 border-b border-surface-200 dark:border-surface-800 pb-3">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-[11px] uppercase tracking-wider font-mono px-2 py-0.5 rounded bg-surface-200 dark:bg-surface-800 text-surface-700 dark:text-surface-200">
                              {selectedNode.node_type}
                            </span>
                            {selectedNode.metadata?.in_cycle && (
                              <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-amber-100 text-amber-800 dark:bg-amber-900 dark:text-amber-200">
                                In Cycle
                              </span>
                            )}
                          </div>
                          {selectedNode.node_type === 'file' &&
                            selectedNode.file_path &&
                            onOpenSource && (
                              <button
                                className="graph-source-link"
                                onClick={() =>
                                  onOpenSource(selectedRepoId, selectedNode.file_path!)
                                }
                              >
                                Open file in Code Explorer
                              </button>
                            )}
                          <h4 className="font-mono text-xs font-semibold text-surface-900 dark:text-surface-100 break-all pt-1">
                            {selectedNode.file_path ?? selectedNode.label}
                          </h4>
                          <div className="flex flex-wrap gap-3 text-[11px] text-surface-500">
                            <span>Language: {selectedNode.language ?? 'unknown'}</span>
                            <span>In: {selectedNode.metadata?.in_degree ?? 0}</span>
                            <span>Out: {selectedNode.metadata?.out_degree ?? 0}</span>
                          </div>
                          {selectedNode.metadata?.resolution_note && (
                            <p className="text-[11px] text-rose-600 dark:text-rose-400">
                              Note: {selectedNode.metadata.resolution_note}
                            </p>
                          )}
                        </div>

                        {/* Outgoing */}
                        <div className="space-y-1.5">
                          <div className="flex items-center gap-1.5 text-xs font-medium text-surface-700 dark:text-surface-200">
                            <ArrowUpRight className="w-3.5 h-3.5 text-brand-500" />
                            <span>Outgoing Dependencies ({outgoingEdges.length})</span>
                          </div>
                          {outgoingEdges.length === 0 ? (
                            <p className="text-[11px] text-surface-400 italic">None</p>
                          ) : (
                            <ul className="space-y-1">
                              {outgoingEdges.map((edge) => {
                                const tgt = nodesById.get(edge.target)
                                return (
                                  <li key={edge.id}>
                                    <button
                                      type="button"
                                      onClick={() => setSelectedNodeId(edge.target)}
                                      className="w-full text-left px-2.5 py-1.5 rounded border border-surface-200 dark:border-surface-800 bg-white dark:bg-surface-900 hover:border-brand-400 text-[11px] font-mono flex items-center justify-between gap-2"
                                    >
                                      <span className="truncate">
                                        {tgt?.file_path ?? tgt?.label ?? edge.target}
                                      </span>
                                      <span
                                        className={`shrink-0 text-[10px] px-1.5 py-0.5 rounded ${
                                          edge.relationship_type === 'unresolved_import'
                                            ? 'bg-rose-100 text-rose-700'
                                            : edge.relationship_type === 'imports_module'
                                              ? 'bg-surface-100 text-surface-600'
                                              : 'bg-brand-50 text-brand-700'
                                        }`}
                                      >
                                        {edge.relationship_type === 'imports_file'
                                          ? 'internal'
                                          : edge.relationship_type === 'unresolved_import'
                                            ? 'unresolved'
                                            : 'external'}
                                      </span>
                                    </button>
                                    {onOpenSource &&
                                    selectedNode.node_type === 'file' &&
                                    selectedNode.file_path &&
                                    edge.metadata.line_numbers?.length ? (
                                      <button
                                        className="graph-source-link"
                                        onClick={() =>
                                          onOpenSource(
                                            selectedRepoId,
                                            selectedNode.file_path!,
                                            edge.metadata.line_numbers!.find(
                                              (n) => Number.isInteger(n) && n > 0,
                                            ),
                                          )
                                        }
                                      >
                                        Open import lines {edge.metadata.line_numbers.join(', ')}
                                      </button>
                                    ) : null}
                                  </li>
                                )
                              })}
                            </ul>
                          )}
                        </div>

                        {/* Incoming */}
                        <div className="space-y-1.5">
                          <div className="flex items-center gap-1.5 text-xs font-medium text-surface-700 dark:text-surface-200">
                            <ArrowDownLeft className="w-3.5 h-3.5 text-emerald-500" />
                            <span>Incoming Dependents ({incomingEdges.length})</span>
                          </div>
                          {incomingEdges.length === 0 ? (
                            <p className="text-[11px] text-surface-400 italic">None</p>
                          ) : (
                            <ul className="space-y-1">
                              {incomingEdges.map((edge) => {
                                const src = nodesById.get(edge.source)
                                return (
                                  <li key={edge.id}>
                                    <button
                                      type="button"
                                      onClick={() => setSelectedNodeId(edge.source)}
                                      className="w-full text-left px-2.5 py-1.5 rounded border border-surface-200 dark:border-surface-800 bg-white dark:bg-surface-900 hover:border-brand-400 text-[11px] font-mono truncate"
                                    >
                                      {src?.file_path ?? src?.label ?? edge.source}
                                    </button>
                                    {onOpenSource &&
                                    src?.node_type === 'file' &&
                                    src.file_path &&
                                    edge.metadata.line_numbers?.length ? (
                                      <button
                                        className="graph-source-link"
                                        onClick={() =>
                                          onOpenSource(
                                            selectedRepoId,
                                            src!.file_path!,
                                            edge.metadata.line_numbers!.find(
                                              (n) => Number.isInteger(n) && n > 0,
                                            ),
                                          )
                                        }
                                      >
                                        Open import lines {edge.metadata.line_numbers.join(', ')}
                                      </button>
                                    ) : null}
                                  </li>
                                )
                              })}
                            </ul>
                          )}
                        </div>
                      </>
                    ) : (
                      <p className="text-xs text-surface-400 italic">
                        Click a node in the graph to inspect details and dependencies.
                      </p>
                    )}

                    {/* Quick Accessible Node Selector List (supports keyboard + direct click) */}
                    <div className="pt-2 border-t border-surface-200 dark:border-surface-800 space-y-1">
                      <span className="text-[11px] font-medium text-surface-500">
                        All Displayed Nodes ({graphData.nodes.length})
                      </span>
                      <div className="max-h-32 overflow-y-auto space-y-1">
                        {graphData.nodes.map((n) => (
                          <button
                            key={n.id}
                            type="button"
                            aria-pressed={n.id === selectedNodeId}
                            onClick={() => setSelectedNodeId(n.id)}
                            className={`w-full text-left px-2 py-1 rounded text-[11px] font-mono truncate ${
                              n.id === selectedNodeId
                                ? 'bg-brand-50 text-brand-700 dark:bg-brand-950/50 dark:text-brand-300 font-semibold'
                                : 'text-surface-600 dark:text-surface-300 hover:bg-surface-200/60 dark:hover:bg-surface-800'
                            }`}
                          >
                            {n.file_path ?? n.label}
                          </button>
                        ))}
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {(viewMode === 'both' || viewMode === 'mermaid') && (
                <MermaidDiagramView
                  diagram={graphData.mermaid_diagram}
                  truncated={graphData.mermaid_truncated}
                  warning={graphData.mermaid_warning}
                />
              )}
            </>
          )}
        </div>
      )}
    </section>
  )
}

export default DependencyGraphPanel

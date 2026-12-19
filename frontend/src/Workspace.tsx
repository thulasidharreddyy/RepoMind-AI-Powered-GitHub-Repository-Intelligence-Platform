import { useCallback, useState, useEffect } from 'react'
import { useLocation } from 'react-router-dom'
import { useReducedMotion } from 'motion/react'
import RepositoryManager from '@/components/RepositoryManager'
import RagChatPanel from '@/components/RagChatPanel'
import AgentWorkflowPanel from '@/components/AgentWorkflowPanel'
import ComparisonPanel from '@/components/ComparisonPanel'
import DependencyGraphPanel from '@/components/DependencyGraphPanel'
import type { Identity } from './utils/useSession'

export default function Workspace({ session }: { session: Identity }) {
  const { state } = useLocation()
  const initialId = typeof state?.repoId === 'string' ? state.repoId : null
  useEffect(() => {
    const id = (
      {
        code: 'repository-manager-panel',
        chat: 'workspace-chat',
        agents: 'workspace-agents',
        compare: 'workspace-comparison',
        graph: 'dependency-graph-panel',
      } as Record<string, string>
    )[state?.tool]
    if (id) document.getElementById(id)?.scrollIntoView({ block: 'start' })
  }, [state])
  const reduced = useReducedMotion() || document.documentElement.dataset.motion === 'reduce'
  const [graphRepoId, setGraphRepoId] = useState<string | null>(initialId)
  const [graphSelectionNonce, setGraphSelectionNonce] = useState(initialId ? 1 : 0)
  const [focusRepoId, setFocusRepoId] = useState<string | null>(initialId)
  const [focusRepoNonce, setFocusRepoNonce] = useState(initialId ? 1 : 0)
  const handleInspectGraph = useCallback(
    (repoId: string) => {
      setGraphRepoId(repoId)
      setGraphSelectionNonce((n) => n + 1)
      if (typeof document !== 'undefined') {
        document
          .getElementById('dependency-graph-panel')
          ?.scrollIntoView({ behavior: reduced ? 'instant' : 'smooth' })
      }
    },
    [reduced],
  )

  const handleNavigateToRepo = useCallback(
    (repoId: string) => {
      setFocusRepoId(repoId)
      setFocusRepoNonce((n) => n + 1)
      if (typeof document !== 'undefined') {
        document
          .getElementById('repository-manager-panel')
          ?.scrollIntoView({ behavior: reduced ? 'instant' : 'smooth' })
      }
    },
    [reduced],
  )

  return (
    <div className="legacy">
      <h1>Workspace</h1>
      {/* Phase 2: GitHub Repository Intelligence & Management */}
      <div className="mt-10">
        <RepositoryManager
          session={session}
          focusRepoId={focusRepoId}
          focusRequestNonce={focusRepoNonce}
          onInspectGraph={handleInspectGraph}
        />
      </div>

      {/* Phase 5: Natural-Language Codebase RAG Q&A */}
      <div className="mt-8">
        <div id="workspace-chat">
          <RagChatPanel initialRepoId={initialId} />
        </div>
      </div>

      {/* Phase 6: Multi-Agent LangGraph Orchestration */}
      <div className="mt-8">
        <p className="evidence-note">
          Python redirect findings can misidentify fixed destinations as user-controlled. Check
          cited code before relying on a result.
        </p>
        <div id="workspace-agents">
          <AgentWorkflowPanel initialRepoId={initialId} />
        </div>
      </div>

      {/* Phase 7: Multi-Repository Comparison */}
      <div className="mt-8">
        <div id="workspace-comparison">
          <ComparisonPanel initialRepoId={initialId} session={session} />
        </div>
      </div>

      {/* Phase 8: Architecture & Dependency Visualization */}
      <div className="mt-8">
        <DependencyGraphPanel
          initialRepoId={graphRepoId}
          selectionNonce={graphSelectionNonce}
          onNavigateToRepository={handleNavigateToRepo}
        />
      </div>
    </div>
  )
}

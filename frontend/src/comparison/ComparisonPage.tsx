import { Link, useLocation, useNavigate } from 'react-router-dom'
import type { Identity } from '../utils/useSession'
import ComparisonPanel from '../components/ComparisonPanel'

export default function ComparisonPage({ session }: { session: Identity }) {
  const navigate = useNavigate()
  const { state } = useLocation()
  const initialRepoId = typeof state?.repoId === 'string' ? state.repoId : null
  return (
    <div className="comparison-page">
      <div className="comparison-page-header">
        <div>
          <Link to={initialRepoId ? `/repositories/${encodeURIComponent(initialRepoId)}` : '/dashboard'} className="comparison-back">
            ← {initialRepoId ? 'Repository overview' : 'Workspace'}
          </Link>
          <h1>Compare repositories</h1>
          <p>Put two owned codebases side by side. Every metric and citation stays bound to its source repository.</p>
        </div>
        <div className="comparison-key" aria-label="Comparison side legend">
          <span><i className="comparison-dot comparison-dot-a" /> Repository A</span>
          <span><i className="comparison-dot comparison-dot-b" /> Repository B</span>
        </div>
      </div>
      <ComparisonPanel
        session={session}
        initialRepoId={initialRepoId}
        onOpenSource={(repoId, source) =>
          navigate(`/repositories/${encodeURIComponent(repoId)}/code`, { state: { source } })
        }
      />
    </div>
  )
}

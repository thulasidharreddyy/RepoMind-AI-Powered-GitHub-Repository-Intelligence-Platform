import { Link, NavLink, useLocation, useNavigate, useParams } from 'react-router-dom'
import DependencyGraphPanel from '../components/DependencyGraphPanel'
import type { Identity } from '../utils/useSession'
import './visualization.css'
export default function VisualizationPage({ session }: { session: Identity }) {
  const { repoId = '' } = useParams(),
    { pathname } = useLocation(),
    navigate = useNavigate()
  const base = '/repositories/' + encodeURIComponent(repoId)
  return (
    <div className="visualization-page">
      <Link to={base}>← Repository overview</Link>
      <h1>
        {pathname.endsWith('/dependencies') ? 'Dependency Explorer' : 'Architecture visualization'}
      </h1>
      <nav aria-label="Repository visualization">
        <NavLink to={base + '/visualization'}>Architecture</NavLink>
        <NavLink to={base + '/dependencies'}>Dependencies</NavLink>
      </nav>
      <p className="visualization-intro">
        Explore static import relationships. External and unresolved modules are shown separately.
        The graph does not imply runtime behavior.
      </p>
      <DependencyGraphPanel
        key={repoId + pathname}
        session={session}
        initialRepoId={repoId}
        initialView={pathname.endsWith('/dependencies') ? 'graph' : 'mermaid'}
        onNavigateToRepository={() => navigate(base)}
        onOpenSource={(id, path, line) => {
          if (
            !path ||
            path.startsWith('/') ||
            path.includes('\\') ||
            path.includes(':') ||
            path.split('/').some((x) => !x || x === '.' || x === '..')
          )
            return
          navigate('/repositories/' + encodeURIComponent(id) + '/code', {
            state: { source: { file_path: path, start_line: line || 1, end_line: line || 1 } },
          })
        }}
      />
    </div>
  )
}

import { Link, NavLink, useNavigate, useParams, useLocation } from 'react-router-dom'
import AgentWorkflowPanel from '../components/AgentWorkflowPanel'
import './agents.css'
export default function AgentPage() {
  const { repoId = '' } = useParams(),
    { pathname } = useLocation(),
    navigate = useNavigate()
  const mode = pathname.endsWith('/docs')
    ? 'documentation'
    : pathname.endsWith('/security')
      ? 'security'
      : 'auto'
  const title =
    mode === 'documentation'
      ? 'Documentation Generator'
      : mode === 'security'
        ? 'Security Dashboard'
        : 'Agent workflows'
  const base = '/repositories/' + encodeURIComponent(repoId)
  return (
    <div className="agent-page">
      <Link to={base}>← Repository overview</Link>
      <h1>{title}</h1>
      <nav aria-label="Repository intelligence">
        <NavLink to={base + '/agents'}>Workflows</NavLink>
        <NavLink to={base + '/docs'}>Documentation</NavLink>
        <NavLink to={base + '/security'}>Security</NavLink>
      </nav>
      <p className="agent-intro">
        {mode === 'documentation'
          ? 'Draft README content, module explanations and API notes from repository evidence. Review the draft before using it.'
          : mode === 'security'
            ? 'Review trust boundaries and evidence-backed observations. This analysis does not establish complete security coverage.'
            : 'Route a question automatically or choose a specialist. Follow the recorded steps and inspect the source.'}
      </p>
      <AgentWorkflowPanel
        key={repoId + mode}
        initialRepoId={repoId}
        lockRepository
        initialMode={mode}
        onSource={(id, source) => {
          const path = source.file_path
          if (
            !path ||
            path.startsWith('/') ||
            path.includes('\\') ||
            path.includes(':') ||
            path.split('/').some((x) => !x || x === '.' || x === '..')
          )
            return
          navigate('/repositories/' + encodeURIComponent(id) + '/code', { state: { source } })
        }}
      />
    </div>
  )
}

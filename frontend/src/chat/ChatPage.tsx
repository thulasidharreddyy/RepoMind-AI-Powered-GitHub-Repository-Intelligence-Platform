import { Link, useNavigate, useParams } from 'react-router-dom'
import RagChatPanel from '../components/RagChatPanel'
export default function ChatPage() {
  const { repoId } = useParams(),
    navigate = useNavigate()
  return (
    <div className="chat-page">
      <Link to={repoId ? '/repositories/' + encodeURIComponent(repoId) : '/dashboard'}>
        ← {repoId ? 'Repository overview' : 'Workspace'}
      </Link>
      <h1>{repoId ? 'Repository chat' : 'Conversation history'}</h1>
      <RagChatPanel
        key={repoId || 'history'}
        initialRepoId={repoId}
        lockRepository={Boolean(repoId)}
        onSource={(id, source) => {
          const path = source.file_path
          if (
            !path ||
            path.startsWith('/') ||
            path.includes('\\') ||
            path.includes(':') ||
            path.split('/').some((p) => !p || p === '..' || p === '.')
          )
            return
          navigate('/repositories/' + encodeURIComponent(id) + '/code', { state: { source } })
        }}
      />
    </div>
  )
}

import { CodePreview } from '../code/CodePreview'
import '../code/code.css'
export function DocumentView({ text }: { text: string }) {
  const parts = text.split(/(```[\s\S]*?(?:```|$))/g)
  return (
    <div className="agent-document">
      {parts.map((part, i) => {
        if (part.startsWith('```')) {
          const n = part.indexOf('\n'),
            lang = part.slice(3, n < 0 ? undefined : n).trim()
          const extensions: Record<string, string> = {
            python: 'py',
            javascript: 'js',
            typescript: 'ts',
            java: 'java',
            go: 'go',
            cpp: 'cpp',
            c: 'c',
          }
          return (
            <CodePreview
              key={i}
              path={'example.' + (extensions[lang] || 'txt')}
              content={n < 0 ? '' : part.slice(n + 1).replace(/```$/, '')}
            />
          )
        }
        return part.split('\n').map((line, j) => {
          const head = /^(#{1,6})\s+(.+)$/.exec(line)
          if (head) return <h3 key={i + '-' + j}>{head[2]}</h3>
          if (/^\s*[-*]\s/.test(line))
            return (
              <p key={i + '-' + j} className="document-item">
                • {line.replace(/^\s*[-*]\s/, '')}
              </p>
            )
          return <p key={i + '-' + j}>{line || '\u00a0'}</p>
        })
      })}
    </div>
  )
}

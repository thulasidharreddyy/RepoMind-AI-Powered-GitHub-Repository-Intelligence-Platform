import { useEffect, useMemo, useRef, useState } from 'react'
import Prism from 'prismjs'
import 'prismjs/components/prism-python'
import 'prismjs/components/prism-javascript'
import 'prismjs/components/prism-typescript'
import 'prismjs/components/prism-java'
import 'prismjs/components/prism-go'
import 'prismjs/components/prism-c'
import 'prismjs/components/prism-cpp'
import 'prismjs/components/prism-jsx'
import 'prismjs/components/prism-tsx'

const languages: Record<string, string> = {
  py: 'python',
  js: 'javascript',
  mjs: 'javascript',
  cjs: 'javascript',
  ts: 'typescript',
  tsx: 'tsx',
  jsx: 'jsx',
  java: 'java',
  go: 'go',
  c: 'c',
  h: 'c',
  cc: 'cpp',
  cpp: 'cpp',
  cxx: 'cpp',
  hpp: 'cpp',
}
function tokens(value: Prism.TokenStream, key = 't'): React.ReactNode {
  if (typeof value === 'string') return value
  return (Array.isArray(value) ? value : [value]).map((t, i) =>
    typeof t === 'string' ? (
      t
    ) : (
      <span key={key + i} className={'token ' + t.type}>
        {typeof t.content === 'string'
          ? t.content
          : tokens(Array.isArray(t.content) ? t.content : [t.content], key + i)}
      </span>
    ),
  )
}
export function CodePreview({
  path,
  content,
  line = 1,
  end = line,
}: {
  path: string
  content: string
  line?: number
  end?: number
}) {
  const lines = useMemo(() => content.split('\n'), [content])
  const [page, setPage] = useState(0)
  const [jump, setJump] = useState('')
  const offset = page * 400,
    part = lines.slice(offset, offset + 400).join('\n')
  const target = useRef<HTMLDivElement>(null)
  useEffect(() => {
    setPage(
      Math.min(Math.floor((lines.length - 1) / 400), Math.floor((Math.max(1, line) - 1) / 400)),
    )
  }, [line, path, lines.length])
  useEffect(() => {
    target.current?.scrollIntoView?.({ block: 'nearest', behavior: 'instant' })
  }, [line, page])
  const lang = languages[path.split('.').pop()?.toLowerCase() || '']
  const grammar = Prism.languages[lang]
  // Very large lines use escaped plain text to keep grammar evaluation bounded.
  const styled = useMemo(
    () => (grammar && part.length < 40000 ? tokens(Prism.tokenize(part, grammar)) : part),
    [part, grammar],
  )
  return (
    <div className="code-preview">
      <form
        className="code-pagination"
        onSubmit={(e) => {
          e.preventDefault()
          const n = Number(jump)
          if (Number.isInteger(n) && n >= 1 && n <= lines.length) setPage(Math.floor((n - 1) / 400))
        }}
      >
        <label>
          Go to line{' '}
          <input
            aria-label="Go to line"
            type="number"
            min={1}
            max={lines.length}
            value={jump}
            onChange={(e) => setJump(e.target.value)}
          />
        </label>
        <button>Go</button>
      </form>
      <div className="code-toolbar">
        <strong>{path}</strong>
        <span>
          {lang || 'Plain text'} · {lines.length} lines
        </span>
      </div>
      <div className="code-scroll" tabIndex={0} aria-label="Source code">
        <div className="line-gutter" aria-hidden>
          {lines.slice(offset, offset + 400).map((_, i) => (
            <div
              ref={offset + i + 1 === line ? target : undefined}
              className={offset + i + 1 >= line && offset + i + 1 <= end ? 'line-selected' : ''}
              key={i}
            >
              {offset + i + 1}
            </div>
          ))}
        </div>
        <pre>
          <code>{styled}</code>
        </pre>
      </div>
      {lines.length > 400 && (
        <div className="code-pagination">
          <button disabled={!page} onClick={() => setPage(page - 1)}>
            Previous lines
          </button>
          <span>
            {offset + 1}–{Math.min(offset + 400, lines.length)}
          </span>
          <button disabled={offset + 400 >= lines.length} onClick={() => setPage(page + 1)}>
            Next lines
          </button>
        </div>
      )}
    </div>
  )
}

import React, { useEffect, useId, useState } from 'react'
import { AlertTriangle, Code2, Copy, Check } from 'lucide-react'
import { sanitizeMermaidSvg } from '@/utils/mermaidSanitizer'

interface MermaidDiagramViewProps {
  diagram: string | null | undefined
  truncated?: boolean
  warning?: string | null
}

const MAX_CLIENT_DIAGRAM_CHARS = 16000

let mermaidInitialized = false

function ensureMermaidInitialized(mermaid: typeof import('mermaid').default): void {
  if (mermaidInitialized) return
  mermaid.initialize({
    startOnLoad: false,
    securityLevel: 'strict',
    htmlLabels: false,
    flowchart: {
      htmlLabels: false,
      curve: 'linear',
    },
  })
  mermaidInitialized = true
}

export const MermaidDiagramView: React.FC<MermaidDiagramViewProps> = ({
  diagram,
  truncated = false,
  warning = null,
}) => {
  const reactId = useId().replace(/[:]/g, '')
  const [renderedSvg, setRenderedSvg] = useState<string | null>(null)
  const [renderError, setRenderError] = useState<string | null>(null)
  const [showSource, setShowSource] = useState(false)
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    let active = true

    if (!diagram || !diagram.trim()) {
      setRenderedSvg(null)
      setRenderError(null)
      return () => {
        active = false
      }
    }

    if (diagram.length > MAX_CLIENT_DIAGRAM_CHARS) {
      setRenderedSvg(null)
      setRenderError(
        `Mermaid diagram exceeds client size guard (${diagram.length} chars > ${MAX_CLIENT_DIAGRAM_CHARS}). Showing plain definition.`,
      )
      return () => {
        active = false
      }
    }

    const header = diagram.trimStart().split(/\r?\n/, 1)[0] ?? ''
    if (!/^(flowchart|graph)\s+(LR|RL|TD|TB|BT)\b/.test(header)) {
      setRenderedSvg(null)
      setRenderError('Unsupported or invalid Mermaid diagram header. Showing plain definition.')
      return () => {
        active = false
      }
    }

    setRenderError(null)
    setRenderedSvg(null)
    void import('mermaid')
        .then(({ default: mermaid }) => {
          if (!active) return
          ensureMermaidInitialized(mermaid)
          const renderId = `repomind-mmd-${reactId}-${Date.now()}`
          return mermaid.render(renderId, diagram)
        })
        .then((res) => {
          if (!active) return
          const clean = sanitizeMermaidSvg(res?.svg ?? '')
          if (!clean) {
            setRenderedSvg(null)
            setRenderError('Rendered Mermaid SVG failed sanitization check.')
            return
          }
          setRenderedSvg(clean)
        })
        .catch((err: unknown) => {
          if (!active) return
          setRenderedSvg(null)
          setRenderError(
            err instanceof Error
              ? `Unable to render Mermaid SVG: ${err.message}`
              : 'Unable to render Mermaid SVG.',
          )
        })

    return () => {
      active = false
    }
  }, [diagram, reactId])

  const handleCopy = async () => {
    if (!diagram || typeof navigator === 'undefined' || !navigator.clipboard) return
    try {
      await navigator.clipboard.writeText(diagram)
      setCopied(true)
      setTimeout(() => setCopied(false), 1800)
    } catch {
      // Clipboard write unavailable in restricted context
    }
  }

  if (!diagram || !diagram.trim()) {
    return (
      <div className="rounded-lg border border-dashed border-surface-300 dark:border-surface-700 p-6 text-center text-xs text-surface-500">
        No Mermaid architecture diagram available for this repository view.
      </div>
    )
  }

  return (
    <div className="space-y-3" data-testid="mermaid-diagram-section">
      {(truncated || warning) && (
        <div className="rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/30 px-3 py-2 text-xs text-amber-800 dark:text-amber-200 flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <div>{warning ?? 'Mermaid diagram was simplified to fit display bounds.'}</div>
        </div>
      )}

      <div className="flex items-center justify-between gap-2">
        <span className="text-xs text-surface-500 font-medium">
          Mermaid Architecture Flowchart (sanitized SVG)
        </span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setShowSource((prev) => !prev)}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-surface-300 dark:border-surface-700 text-xs text-surface-700 dark:text-surface-200 hover:bg-surface-100 dark:hover:bg-surface-800"
          >
            <Code2 className="w-3.5 h-3.5" />
            {showSource ? 'Hide Definition' : 'View Definition'}
          </button>
          <button
            type="button"
            onClick={handleCopy}
            className="inline-flex items-center gap-1 px-2.5 py-1 rounded border border-surface-300 dark:border-surface-700 text-xs text-surface-700 dark:text-surface-200 hover:bg-surface-100 dark:hover:bg-surface-800"
          >
            {copied ? (
              <Check className="w-3.5 h-3.5 text-green-600" />
            ) : (
              <Copy className="w-3.5 h-3.5" />
            )}
            {copied ? 'Copied' : 'Copy Mermaid'}
          </button>
        </div>
      </div>

      {!renderedSvg && !renderError && <p role="status">Rendering architecture diagram…</p>}
      {renderError && (
        <div
          className="rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/30 p-3 text-xs text-amber-800 dark:text-amber-200"
          role="status"
        >
          {renderError}
        </div>
      )}

      {renderedSvg && !renderError && (
        <div
          data-testid="mermaid-svg-container"
          className="rounded-lg border border-surface-200 dark:border-surface-800 bg-white dark:bg-surface-950 p-4 overflow-x-auto"
          // SVG output comes strictly from Mermaid securityLevel='strict' + sanitizeMermaidSvg XML sanitizer
          dangerouslySetInnerHTML={{ __html: renderedSvg }}
        />
      )}

      {(showSource || Boolean(renderError)) && (
        <pre
          data-testid="mermaid-source-preview"
          className="rounded-lg border border-surface-200 dark:border-surface-800 bg-surface-50 dark:bg-surface-950 p-3 text-xs font-mono text-surface-800 dark:text-surface-200 whitespace-pre-wrap overflow-x-auto max-h-64"
        >
          {diagram}
        </pre>
      )}
    </div>
  )
}

export default MermaidDiagramView

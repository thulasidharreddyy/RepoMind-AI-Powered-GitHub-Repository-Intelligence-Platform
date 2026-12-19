/**
 * Strip potentially dangerous elements and attributes from generated SVG markup
 * so repository-supplied strings never execute scripts or untrusted HTML.
 */
export function sanitizeMermaidSvg(rawSvg: string): string | null {
  if (!rawSvg || !rawSvg.includes('<svg')) {
    return null
  }
  if (typeof DOMParser === 'undefined' || typeof XMLSerializer === 'undefined') {
    return null
  }
  const parser = new DOMParser()
  const doc = parser.parseFromString(rawSvg, 'image/svg+xml')
  const parserError = doc.querySelector('parsererror')
  const root = doc.documentElement
  if (parserError || !root || root.tagName.toLowerCase() !== 'svg') {
    return null
  }

  const forbiddenTags = new Set([
    'script',
    'foreignobject',
    'iframe',
    'object',
    'embed',
    'applet',
    'meta',
    'link',
  ])

  const walkAndClean = (el: Element): void => {
    const children = Array.from(el.children)
    for (const child of children) {
      if (forbiddenTags.has(child.tagName.toLowerCase())) {
        child.remove()
      } else {
        walkAndClean(child)
      }
    }
    for (const attr of Array.from(el.attributes)) {
      const name = attr.name.toLowerCase()
      const val = attr.value.trim().toLowerCase()
      if (name.startsWith('on')) {
        el.removeAttribute(attr.name)
      } else if (
        (name === 'href' || name === 'xlink:href' || name === 'src') &&
        (val.startsWith('javascript:') || val.startsWith('data:text/html'))
      ) {
        el.removeAttribute(attr.name)
      }
    }
  }

  walkAndClean(root)
  return new XMLSerializer().serializeToString(root)
}

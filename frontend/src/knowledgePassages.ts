import type { Root, Element, Text } from 'hast'
import type { RootContent } from 'mdast'
import { unified } from 'unified'
import remarkParse from 'remark-parse'
import remarkGfm from 'remark-gfm'
import type { Passage } from './knowledgeApi.js'
import type { Cue } from './videoTimeline.js'
import { playbackLinks } from './videoLink.js'

const parser = unified().use(remarkParse).use(remarkGfm)

// Flatten only the preview. Navigation and citations keep the original Markdown,
// and links in an excerpt never become interactive inside a navigation button.
function previewText(node: RootContent): string {
  if ('children' in node) {
    const separator = node.type === 'tableRow' ? ' · '
      : ['list', 'listItem', 'table', 'blockquote'].includes(node.type) ? '\n' : ''
    return node.children.map(previewText).join(separator)
  }
  if (node.type === 'image' || node.type === 'imageReference') return node.alt ?? ''
  if (node.type === 'html') return ''
  return 'value' in node ? node.value : ' '
}

export function passagePreview(passage: Passage) {
  if (passage.kind === 'transcript') return passage.text
  return parser.parse(passage.text).children.map(previewText).filter(Boolean).join('\n') || passage.text
}

// Captions may share a timestamp, and a long cue may span multiple indexed passages.
export function cueAtPassage(cues: Cue[], passage: Passage) {
  const words = passage.text.trim().split(/\s+/).map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
  const pattern = new RegExp(words.join('\\s+'))
  for (const [index, cue] of cues.entries()) {
    if (passage.seconds !== null && cue.seconds !== passage.seconds) continue
    const found = pattern.exec(cue.text)
    if (found) return { index, start: found.index, end: found.index + found[0].length }
  }
}

// Locate the exact saved Markdown, then map through the same source-line and
// timestamp replacements used by NoteBody. A stale quote must not highlight a
// different paragraph just because it shares some words.
export function markPassage(content: string, passage: Passage, source?: string) {
  const index = content.indexOf(passage.text)
  if (index < 0) return []
  const start = playbackLinks(content.slice(0, index), source).length
  const end = playbackLinks(content.slice(0, index + passage.text.length), source).length

  // Mark text leaves only, preserving tables, links, heading text and the
  // rendered UTF-16 offsets used for annotations.
  function visit(parent: Root | Element, markdown: string) {
    for (let i = parent.children.length - 1; i >= 0; --i) {
      const child = parent.children[i]
      const pos = child.position ?? parent.position
      let from = pos?.start.offset
      const to = pos?.end.offset
      if (from !== undefined && from >= end || to !== undefined && to <= start) continue
      if (child.type === 'element') {
        visit(child, markdown)
      } else if (child.type === 'text' && child.value.trim() && from !== undefined) {
        const value = child.value
        // Fenced and inline code inherit the position of their surrounding
        // delimiters, which can precede the actual text by several characters.
        if (to !== undefined && to - from !== value.length && (start > from || end < to)) {
          const offset = markdown.slice(from, to).indexOf(value.trimEnd())
          if (offset >= 0) from += offset
        }
        const left = Math.max(0, start - from)
        const right = Math.min(value.length, end - from)
        if (left >= right) continue
        const text = (value: string): Text => ({ type: 'text', value })
        const hit: Element = { type: 'element', tagName: 'mark', properties: { className: ['passage-hit'] },
          children: [text(value.slice(left, right))] }
        parent.children.splice(i, 1, text(value.slice(0, left)), hit, text(value.slice(right)))
      }
    }
  }
  return [() => (tree: Root, file: { toString: () => string }) => visit(tree, file.toString())]
}

import type { Heading, RootContent } from 'mdast'
import { unified } from 'unified'
import remarkParse from 'remark-parse'
import remarkGfm from 'remark-gfm'
import { strToU8, zipSync } from 'fflate'

export interface ExportOptions {
  cover: boolean
  toc: boolean
  source: boolean
  transcript: boolean
  annotations: boolean
}

export interface ExportNote {
  title: string
  content: string
  url?: string
  transcript?: string
  annotations?: { quote: string; comment: string }[]
}

const parser = unified().use(remarkParse).use(remarkGfm)
const sourceLine = /^视频来源：<([^>\r\n]+)>(?:\r?\n(?:\r?\n)?|$)/
export const embeddedSource = (content: string) => sourceLine.exec(content)?.[1] ?? ''

export function filename(title: string) {
  const clean = title.replace(/[\\/:*?"<>|\x00-\x1f\u202a-\u202e\u2066-\u2069]/g, '_').trim()
  const name = Array.from(clean).slice(0, 60).join('').replace(/^[. ]+|[. ]+$/g, '') || '未命名笔记'
  return /^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(name) ? '_' + name : name
}

export function bundle(files: { name: string; data: Uint8Array }[]) {
  return zipSync(Object.fromEntries(files.map(({ name, data }, index) =>
    [String(index + 1).padStart(3, '0') + ' - ' + name, data])), { level: 4 })
}

// Only emit trusted markup. Text, attributes and WordprocessingML use the same escaping.
export function escapeMarkup(value: string) {
  return value.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]/g, '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}

export function safeLink(value?: string) {
  if (!value || !/^https?:\/\//i.test(value) || /[<>"\s\x00-\x1f]/.test(value)) return ''
  try {
    const url = new URL(value)
    return url.username || url.password ? '' : value
  } catch { return '' }
}

export function plainText(node: RootContent): string {
  if ('children' in node) return node.children.map(plainText).join('')
  if (node.type === 'image' || node.type === 'imageReference') return node.alt ?? ''
  if (node.type === 'html') return ''
  return 'value' in node ? node.value : ' '
}

function appendix(note: ExportNote, options: ExportOptions) {
  const entries = []
  if (options.annotations && note.annotations?.length) entries.push({
    title: '个人批注',
    items: note.annotations.map(mark => ({ quote: mark.quote, paragraph: mark.comment })),
  })
  if (options.transcript && note.transcript?.trim()) entries.push({
    title: '原文字幕', items: [{ quote: '', paragraph: note.transcript }],
  })
  return entries
}

export function prepareDocument(note: ExportNote, options: ExportOptions) {
  const content = note.content.replace(sourceLine, '')
  const source = options.source ? safeLink(embeddedSource(note.content) || note.url) : ''
  const nodes = parser.parse(content).children
  const refs = new Map<string, string>()
  for (const node of nodes) if (node.type === 'definition') refs.set(node.identifier, node.url)
  // Append literal text as nodes, never parse private notes or subtitles as Markdown.
  for (const { title, items } of appendix(note, options)) {
    nodes.push({ type: 'heading', depth: 2, children: [{ type: 'text', value: title }] })
    for (const item of items) {
      if (item.quote) nodes.push({ type: 'blockquote', children: [
        { type: 'paragraph', children: [{ type: 'text', value: item.quote }] },
      ] })
      if (item.paragraph) nodes.push({ type: 'paragraph', children: [{ type: 'text', value: item.paragraph }] })
    }
  }
  const headings = nodes.filter((node): node is Heading => node.type === 'heading')
  const depth = headings.reduce((min, heading) => Math.min(min, heading.depth), 6)
  const outline = headings.map((heading, i) => ({
    name: plainText(heading).trim() || '无标题章节', depth: heading.depth - depth, id: 'chapter' + (i + 1),
  }))
  return { title: note.title.trim() || '未命名笔记', source, nodes, outline, refs, options }
}
export type ExportDocument = ReturnType<typeof prepareDocument>

const literal = (text: string) => text.replace(/([\\`*{}[\]()#+.!|><~_-])/g, '\\$1')
const quoted = (text: string) => '> ' + literal(text).replace(/\r?\n/g, '\n> ')

export function markdown(note: ExportNote, options: ExportOptions) {
  const parts: string[] = []
  if (options.cover) parts.push('# ' + literal(note.title.trim() || '未命名笔记'))
  const source = options.source && !embeddedSource(note.content) && safeLink(note.url)
  if (source) parts.push('视频来源：<' + source + '>')
  if (options.toc) {
    const headings = parser.parse(note.content).children.filter((node): node is Heading => node.type === 'heading')
    if (headings.length) {
      const depth = headings.reduce((min, heading) => Math.min(min, heading.depth), 6)
      parts.push('## 目录\n\n' + headings.map(h => '  '.repeat(h.depth - depth) + '- ' + literal(plainText(h))).join('\n'))
    }
  }
  parts.push(options.source ? note.content : note.content.replace(sourceLine, ''))
  for (const { title, items } of appendix(note, options)) {
    parts.push('## ' + title)
    for (const item of items) {
      if (item.quote) parts.push(quoted(item.quote))
      if (item.paragraph) parts.push(literal(item.paragraph).replace(/\r?\n/g, '  \n'))
    }
  }
  return strToU8(parts.join('\n\n'))
}

// Serialize an allowlist of GFM nodes. No raw HTML, remote images, scripts, fonts or stylesheets.
export function htmlPage(doc: ExportDocument, index = 0) {
  const id = 'note' + index + '-'
  const markup = escapeMarkup
  function link(url: string | undefined, body: string) {
    const href = safeLink(url)
    return href ? `<a href="${markup(href)}" rel="noopener noreferrer" target="_blank">${body}</a>` : body
  }
  let chapter = 0
  function render(node: RootContent, top = false): string {
    if (node.type === 'table') {
      const rows = node.children.map((row, i) => {
        const tag = i ? 'td' : 'th'
        return '<tr>' + row.children.map(cell => '<' + tag + '>' + render(cell) + '</' + tag + '>').join('') + '</tr>'
      })
      return '<table><thead>' + rows[0] + '</thead><tbody>' + rows.slice(1).join('') + '</tbody></table>'
    }
    const inner = 'children' in node ? node.children.map(child => render(child)).join('') : ''
    switch (node.type) {
      case 'heading': {
        const level = Math.min(6, node.depth + 1)
        const anchor = top ? ' id="' + id + doc.outline[chapter++].id + '"' : ''
        return `<h${level}${anchor}>${inner}</h${level}>`
      }
      case 'paragraph': return '<p>' + inner + '</p>'
      case 'text': return markup(node.value).replace(/\r?\n/g, '<br>')
      case 'blockquote': return '<blockquote>' + inner + '</blockquote>'
      case 'emphasis': return '<em>' + inner + '</em>'
      case 'strong': return '<strong>' + inner + '</strong>'
      case 'delete': return '<del>' + inner + '</del>'
      case 'link': return link(node.url, inner)
      case 'linkReference': return link(doc.refs.get(node.identifier), inner)
      case 'image': case 'imageReference': return markup(node.alt ?? '')
      case 'footnoteReference': return '<sup>[' + markup(node.identifier) + ']</sup>'
      case 'footnoteDefinition': return '<aside>[' + markup(node.identifier) + '] ' + inner + '</aside>'
      case 'inlineCode': return '<code>' + markup(node.value) + '</code>'
      case 'code': return '<pre><code>' + markup(node.value) + '</code></pre>'
      case 'thematicBreak': return '<hr>'
      case 'break': return '<br>'
      case 'list': return node.ordered ? `<ol start="${node.start ?? 1}">${inner}</ol>` : '<ul>' + inner + '</ul>'
      case 'listItem': return '<li>' + (node.checked == null ? '' : node.checked ? '☑ ' : '☐ ') + inner + '</li>'
      case 'tableCell': return inner
      default: return ''
    }
  }
  const title = markup(doc.title)
  const intro = `<header class="${doc.options.cover ? 'cover' : 'title'}"><small>灵感笔记　 /　 INSPIRATION NOTES</small><h1>${title}</h1>${
    doc.source ? '<div>' + link(doc.source, markup(doc.source)) + '</div>' : ''}</header>`
  const toc = doc.options.toc && doc.outline.length ? '<nav><b>目录</b>' + doc.outline.map(section =>
    `<a style="margin-left:${section.depth}em" href="#${id + section.id}">${markup(section.name)}</a>`).join('') + '</nav>' : ''
  return { title: doc.title, markup: '<article>' + intro + toc + doc.nodes.map(node => render(node, true)).join('\n') + '</article>' }
}

const pageStyles = `
*{box-sizing:border-box}body{margin:auto;max-width:840px;padding:clamp(18px,5vw,48px);font:16px/1.88 "Microsoft YaHei","PingFang SC",sans-serif;color:#233b31;overflow-wrap:anywhere}
header{border-bottom:1px solid #b9d1c3;margin-bottom:2em;padding:1em 0 1.6em}
small,header div{color:#527865;font-size:.8em}small{letter-spacing:.13em}a{color:#25694f;text-underline-offset:3px}
h1,h2,h3,h4,h5,h6{line-height:1.45;break-after:avoid;margin:1.6em 0 .55em;color:#1a4736}
h1{margin:.55em 0;font-size:2em}h2{font-size:1.5em}h3{font-size:1.32em}h4,h5,h6{font-size:1.1em}
.cover{padding:18% 6%;background:#edf5ef;border-top:4px solid #32634d}
nav{padding:1.1em 1.5em;background:#f4f7f4;border-radius:8px;margin-bottom:2em}
nav b{display:block;margin-bottom:.5em}nav a{display:block;text-decoration:none;padding:.15em 0}
blockquote{border-left:3px solid #8fad97;padding:.4em 1.2em;margin:1em 0;background:#f4f7f4}
p{margin:.5em 0}li p:first-child{display:inline}li{margin:.35em 0}
pre,code{font: .92em/1.7 Consolas,monospace;white-space:pre-wrap;background:#f1f4f1;padding:.14em .3em;border-radius:4px}
pre{padding:1em}pre code{font:inherit;padding:0}hr{border:0;border-top:1px solid #cadad0}
table{border-collapse:collapse;width:100%;font-size:.92em;margin:1em 0}td,th{border:1px solid #cadad0;padding:.5em .8em;text-align:left}
th{background:#eaf3ed;font-weight:bold}tr{break-inside:avoid}article+article{margin-top:6em}
@page{size:A4;margin:20mm 18mm 21mm;@bottom-left{content:"灵感笔记";font:9pt sans-serif;color:#577263}
@bottom-right{content:counter(page) "  /  " counter(pages);font:9pt sans-serif;color:#577263}}
@media print{body{font-size:10.8pt;padding:0;max-width:none;print-color-adjust:exact}
.cover{padding:80mm 10mm 15mm;break-after:page}article+article{margin:0;break-before:page}
p{orphans:2;widows:2}a{color:inherit}table{table-layout:fixed}td,th{padding:.35em .55em}}
`

export function htmlDocument(documents: ReturnType<typeof htmlPage>[]) {
  const title = documents.length === 1 ? documents[0].title : '灵感笔记 · ' + documents.length + ' 篇笔记'
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${escapeMarkup(title)}</title><style>${pageStyles}</style></head><body>${documents.map(page => page.markup).join('\n')}</body></html>`
}

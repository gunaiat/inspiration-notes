export const aiTextLimit = 60_000
export const instructionLimit = 2_000

export function fileTitle(filename: string) {
  const name = filename.replace(/\.[^.]+$/, '').trim() || '未命名笔记'
  return name.slice(0, 200).replace(/[\uD800-\uDBFF]$/, '')
}

export function withSource(body: string, source?: string) {
  return source ? '视频来源：<' + source + '>\n\n' + body : body
}

// Extract a single leading Markdown heading. Never discard generated text if
// the title is missing, too long for the editor or the only line returned.
export function aiDraft(markdown: string, filename: string, source?: string, original?: string) {
  const heading = /^(?:[ \t]*\r?\n)*[ ]{0,3}#[ \t]+([^\r\n]+)\r?\n/.exec(markdown)
  const title = heading?.[1].trim()
  const rest = heading ? markdown.slice(heading[0].length).replace(/^(?:[ \t]*\r?\n)+/, '') : ''
  const useHeading = title && title.length <= 200 && rest.trim()
  const body = (useHeading ? rest : markdown) + (original ? '\n\n---\n\n## 原文\n\n' + original : '')
  return { title: useHeading ? title : fileTitle(filename), content: withSource(body, source) }
}

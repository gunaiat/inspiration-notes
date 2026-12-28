export interface NoteSection {
  title: string
  level: number
  start: number
  end: number
}

// Rendered Markdown can omit punctuation or duplicate phrases. Offer a direct
// replacement only when the selection identifies one exact range in the draft.
export function findSelection(content: string, text: string) {
  if (!text || text.length > 12_000) return
  const draft = content.replace(/\r\n?/g, '\n')
  const start = draft.indexOf(text)
  if (start < 0 || start !== draft.lastIndexOf(text)) return
  if (start < (/^视频来源：<[^>\n]+>/.exec(draft)?.[0].length ?? 0)) return
  return { start, end: start + text.length }
}

// Half-open UTF-16 offsets into the original Markdown. A section includes its
// heading and descendants, but never the following sibling or its heading.
export function noteSections(content: string): NoteSection[] {
  const sections: NoteSection[] = []
  const parents: NoteSection[] = []
  let fence = ''
  let candidate: { start: number; title: string } | undefined

  function append(start: number, level: number, title: string) {
    while (parents.length && parents[parents.length - 1].level >= level) parents.pop()!.end = start
    const section = { start, end: content.length, level, title: title || '无标题章节' }
    sections.push(section)
    parents.push(section)
  }

  for (const row of content.matchAll(/[^\r\n]*(?:\r\n?|\n|$)/g)) {
    const line = row[0].replace(/[\r\n]+$/, '')
    const marker = /^ {0,3}(\x60{3,}|~{3,})(.*)$/.exec(line)
    if (fence) {
      if (marker && marker[1].startsWith(fence) && !marker[2].trim()) fence = ''
      continue
    }
    if (marker && (marker[1][0] === '~' || !marker[2].includes('\x60'))) {
      fence = marker[1]
      candidate = undefined
      continue
    }
    const heading = /^ {0,3}(#{1,6})(?:[ \t]+(.*)|$)/.exec(line)
    if (heading) {
      const title = (heading[2] ?? '').trimEnd().replace(/(?:^|[ \t])#+$/, '').trim()
      append(row.index, heading[1].length, title)
      candidate = undefined
      continue
    }
    const underline = /^ {0,3}(=+|-+)[ \t]*$/.exec(line)
    if (candidate && underline) append(candidate.start, underline[1][0] === '=' ? 1 : 2, candidate.title)
    candidate = !underline && !/^(?: {4}|\t| {0,3}(?:>|(?:[-*+]|\d+[.)])\s))/.test(line) && line.trim()
      ? { start: row.index, title: line.trim() } : undefined
  }
  return sections
}

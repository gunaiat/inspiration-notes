export const reviewKinds = { missing: '遗漏要点', inaccurate: '表述偏差', duplicate: '内容重复', logic: '逻辑断层' }

interface Suggestion {
  kind: keyof typeof reviewKinds
  reason: string
  original: string
  replacement: string
  evidence: string
}

export interface Correction extends Suggestion {
  start: number
  end: number
}

export interface ReviewReport {
  suggestions: Correction[]
  partial: boolean
  discarded: number
}

const sourceLine = /^\uFEFF?[ \t]*视频来源：<[^>\r\n]+>[ \t]*(?:\r?\n|\r|$)/

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function validItem(item: unknown): item is Suggestion {
  return isRecord(item) && typeof item.kind === 'string' && Object.hasOwn(reviewKinds, item.kind)
    && typeof item.reason === 'string' && !!item.reason.trim() && item.reason.length <= 1000
    && typeof item.evidence === 'string' && !!item.evidence.trim() && item.evidence.length <= 1000
    && typeof item.original === 'string' && !!item.original.trim() && item.original.length <= 3000
    && typeof item.replacement === 'string' && item.replacement.length <= 6000
    && item.replacement.trim() !== item.original.trim() && !item.replacement.includes('视频来源：')
    && (!!item.replacement.trim() || (item.replacement === '' && item.kind === 'duplicate'))
}

// Resolve positions against the exact Markdown in the browser. JS text offsets are UTF-16
// code units, so a character index from the Python service would be unsafe around emoji.
export function readReport(data: unknown, content: string, transcript: string): ReviewReport {
  const invalid = new Error('建议与当前笔记或原文不符，未修改笔记。请重新打开笔记后再试。')
  if (!isRecord(data) || !Array.isArray(data.suggestions) || typeof data.partial !== 'boolean'
    || typeof data.discarded !== 'number' || !Number.isInteger(data.discarded) || data.discarded < 0
    || data.suggestions.length + data.discarded > 12 || (!data.suggestions.length && data.discarded)) throw invalid
  const first = sourceLine.exec(content)?.[0].length ?? 0
  const suggestions = data.suggestions.map(item => {
    if (!validItem(item) || !transcript.includes(item.evidence)) throw invalid
    const start = content.indexOf(item.original)
    if (start < first || start !== content.lastIndexOf(item.original)) throw invalid
    return { ...item, start, end: start + item.original.length }
  }).sort((a, b) => a.start - b.start)
  if (suggestions.some((item, i) => i > 0 && suggestions[i - 1].end > item.start)) throw invalid
  return { suggestions, partial: data.partial, discarded: data.discarded }
}

// All replacements refer to the same revision. Never search the modified text for
// subsequent targets, since an earlier suggestion can introduce the same phrase.
export function applyCorrections(content: string, selected: Correction[]) {
  if (!selected.length) throw new Error('请先选择要采纳的建议。')
  let cursor = 0
  const parts: string[] = []
  const changes = [...selected].sort((a, b) => a.start - b.start)
  for (const change of changes) {
    if (change.start < cursor || content.slice(change.start, change.end) !== change.original)
      throw new Error('正文已变化，未应用建议。请重新核对。')
    parts.push(content.slice(cursor, change.start), change.replacement)
    cursor = change.end
  }
  parts.push(content.slice(cursor))
  const result = parts.join('')
  if (result.length > 1_000_000) throw new Error('应用后将超过 100 万字符，请减少选中的建议。')
  if (!result.replace(sourceLine, '').trim()) throw new Error('应用后正文将为空，已保留原笔记。')
  return { content: result, selection: { start: changes[0].start, end: changes[0].start + changes[0].replacement.length } }
}

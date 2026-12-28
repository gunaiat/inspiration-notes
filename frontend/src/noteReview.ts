export const detailNames = { concise: '简洁', standard: '标准', detailed: '详细', deep: '深入' } as const

interface Finding {
  kind: '数据' | '术语' | '案例'
  label: string
  excerpt: string
}

const figures = /(?<![\d.])\d{1,16}(?:\.\d{1,12})?\s*(?:%|％|万元|亿元|毫秒|分钟|小时|个月|千米|公里|公斤|倍|元|年|秒|天|周|GB|MB|ms|℃)/gi
const normalize = (value: string) => value.toLowerCase().replace(/\s/g, '').replace(/％/g, '%')

// Compare with the current local edits. These are review candidates, not a completeness score.
export function reviewNote(content: string, transcript: string) {
  const text = content.replace(/^视频来源：<[^>]+>\s*/, '')
  const body = normalize(text)
  const numbers = new Set(Array.from(text.matchAll(figures), match => normalize(match[0])))
  const groups: Record<Finding['kind'], Finding[]> = { 数据: [], 术语: [], 案例: [] }
  const seen = new Set<string>()
  const terms = new Map<string, { label: string; line: string; repeated: boolean }>()
  function remember(kind: Finding['kind'], label: string, line: string) {
    if (groups[kind].length >= 6) return
    const key = normalize(label)
    if (!key || seen.has(key)) return
    seen.add(key)
    if (kind === '数据' ? numbers.has(key) : body.includes(key)) return
    const start = Math.max(0, line.indexOf(label) - 24)
    groups[kind].push({ kind, label, excerpt: line.slice(start, start + 120) })
  }
  for (const raw of transcript.split('\n')) {
    const line = raw.trim().replace(/^\[\d\d:\d\d:\d\d\]\s*/, '')
    for (const [term] of line.matchAll(/\b[A-Za-z][\w+#-]{2,30}\b/g)) {
      const key = term.toLowerCase()
      const first = terms.get(key)
      if (first) first.repeated = true
      else terms.set(key, { label: term, line, repeated: false })
    }
    for (const match of line.matchAll(/(?:「([^」]{2,24})」|“([^”]{2,24})”|《([^》]{2,24})》)/g)) {
      remember('术语', match[1] || match[2] || match[3], line)
    }
    for (const [figure] of line.matchAll(figures)) {
      remember('数据', figure, line)
    }
    const example = /(?:举个例子|例如|比如|以此为例|案例)[，,：:\s]*([^。，、？！\s]{3,16})/.exec(line)
    if (example) remember('案例', example[1], line)
  }
  for (const term of terms.values()) if (term.repeated) remember('术语', term.label, term.line)
  return Object.entries(groups).filter(([, items]) => items.length).map(([kind, items]) => ({ kind, items }))
}

export interface Check {
  kind: '标题层级' | '表格格式' | '重复内容' | '时间戳' | '可能截断'
  message: string
  excerpt: string
  line: number
  start: number
  end: number
}

// Only unescaped pipes separate cells in GFM. Ignore optional outer delimiters.
function cells(text: string) {
  if (!text.includes('|')) return []
  const parts = text.replace(/\\./g, 'x').split('|')
  if (parts.length < 2) return []
  if (!parts[0]) parts.shift()
  if (!parts.at(-1)) parts.pop()
  return parts.map(cell => cell.trim())
}

const cue = /(?:^|[\s[(（【])\d{1,2}[:：]\d{2}[:：]\d{2}(?:$|[\s\])）】])/
export function inspectNote(content: string, timestamps = false) {
  const checks: Check[] = []
  const counts = new Map<Check['kind'], number>()
  const paragraphs = new Map<string, number>()
  let tables = 0, depth = 0, headings = 0, width = 0
  let fence = '', offset = 0
  let opening: Position | undefined, last: Position | undefined
  let previous: { position: Position; values: string[] } | undefined
  interface Position { start: number; end: number; line: number; excerpt: string }

  function add(kind: Check['kind'], message: string, position: Position) {
    const count = counts.get(kind) ?? 0
    counts.set(kind, count + 1)
    if (count < 6) checks.push({ kind, message, ...position })
  }

  const lines = content.split('\n')
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i], text = line.trim()
    const start = offset
    offset += line.length + 1
    if (fence) {
      if (text.startsWith(fence) && /^ {0,3}(?:\x60+|~+)\s*$/.test(line)) fence = ''
      continue
    }
    if (!text || /^(?: {4}|\t)/.test(line)) { previous = undefined; width = 0; continue }
    const position = { line: i + 1, start, end: start + line.trimEnd().length, excerpt: text.slice(0, 110) }
    const marker = /^(\x60{3,}|~{3,})/.exec(text)
    if (marker) {
      fence = marker[1]
      opening = position
      previous = last = undefined
      width = 0
      continue
    }
    last = position
    const heading = /^(#{1,6})\s+(.+)/.exec(text)
    if (heading) {
      headings++
      const level = heading[1].length
      if (level > (depth || 1) + 1) add('标题层级', '标题跳级，建议检查章节归属。', position)
      depth = level
      if (!timestamps && cue.test(heading[2])) add('时间戳', '标题包含视频时间，可移至原文字幕。', position)
      previous = undefined
      width = 0
      continue
    }
    if (!timestamps && /^[[(（【]?\d{1,2}[:：]\d{2}[:：]\d{2}(?:\s|[\])）】])/.test(text)) {
      add('时间戳', '段首带有时间标记，请核对是否需要保留。', position)
    }
    const values = cells(text)
    if (previous && values.length && values.every(v => /^:?-+:?$/.test(v))) {
      width = previous.values.length
      if (values.length === width) tables++
      else add('表格格式', '分隔行的列数与表头不一致。', position)
    } else if (width && values.length && values.length !== width) {
      add('表格格式', '表头有 ' + width + ' 列，这一行有 ' + values.length + ' 列。', position)
    } else if (!width && previous && text.startsWith('|') && previous.position.excerpt.startsWith('|')) {
      add('表格格式', '未识别到表头分隔行，请检查表格。', previous.position)
      width = previous.values.length
    }
    if (!values.length) width = 0
    previous = values.length ? { values, position } : undefined
    if (values.length || text.length < 24 || text.startsWith('>')) continue
    const key = text.replace(/\s+/g, ' ')
    const earlier = paragraphs.get(key)
    if (earlier) add('重复内容', '与第 ' + earlier + ' 行内容相同，请核对是否重复。', position)
    else paragraphs.set(key, i + 1)
  }
  if (fence && opening) add('可能截断', '代码块尚未闭合，请检查末尾内容。', opening)
  else if (last && /^(?:#{1,6}\s|[-*+]\s*$)|[，、：,（【]$/.test(last.excerpt) && last.end - last.start <= 110) {
    add('可能截断', '正文可能还没写完，建议检查结尾。', last)
  }
  const total = [...counts.values()].reduce((sum, n) => sum + n, 0)
  return { checks, total, tables, headings, characters: content.replace(/\s/g, '').length }
}

import type { NoteSection } from './noteSections.js'

export interface Side { number: number; text: string }
export interface DiffRow {
  left?: Side
  right?: Side
  status: 'same' | 'added' | 'removed' | 'changed'
}

// Avoid a quadratic matrix for a full-length transcript. Align common lines
// first, then run an exact LCS on small gaps only.
function matches(a: string[], b: string[]) {
  const pairs: [number, number][] = []
  let budget = 2_000_000
  function align(i: number, end: number, j: number, stop: number, depth: number) {
    while (i < end && j < stop && a[i] === b[j]) pairs.push([i++, j++])
    let tail = 0
    while (i < end && j < stop && a[end - 1] === b[stop - 1]) { end--; stop--; tail++ }
    const rows = end - i, cols = stop - j
    if (rows && cols && rows * cols <= Math.min(250_000, budget)) {
      budget -= rows * cols
      const stride = cols + 1
      const scores = new Uint32Array((rows + 1) * stride)
      for (let r = rows - 1; r >= 0; r--) {
        for (let c = cols - 1; c >= 0; c--) {
          const k = r * stride + c
          scores[k] = a[i + r] === b[j + c] ? scores[k + stride + 1] + 1 : Math.max(scores[k + stride], scores[k + 1])
        }
      }
      for (let r = 0, c = 0; r < rows && c < cols;) {
        const k = r * stride + c
        if (a[i + r] === b[j + c]) pairs.push([i + r++, j + c++])
        else if (scores[k + stride] >= scores[k + 1]) r++
        else c++
      }
    } else if (rows && cols && depth < 16) {
      const positions = new Map<string, number>()
      for (let k = j; k < stop; k++) if (b[k].trim()) positions.set(b[k], positions.has(b[k]) ? -1 : k)
      let x = -1, y = -1, distance = Infinity
      for (let k = i; k < end; k++) {
        const candidate = positions.get(a[k])
        if (candidate == null || candidate < 0) continue
        const score = Math.abs((k - i) / rows - .5) + Math.abs((candidate - j) / cols - .5)
        if (score < distance) { distance = score; x = k; y = candidate }
      }
      if (x >= 0) {
        align(i, x, j, y, depth + 1)
        pairs.push([x, y])
        align(x + 1, end, y + 1, stop, depth + 1)
      }
    }
    for (let k = 0; k < tail; k++) pairs.push([end + k, stop + k])
  }
  align(0, a.length, 0, b.length, 0)
  return pairs
}

function lines(content: string) {
  if (!content) return []
  // A single malformed import can contain hundreds of thousands of blank lines.
  const result = content.split(/\r?\n/, 30001)
  return result.length > 30000 ? [content] : result
}

export function compareLines(current: string, reference: string) {
  const a = lines(current), b = lines(reference)
  const rows: DiffRow[] = []
  const counts = { added: 0, removed: 0, changed: 0, same: 0 }
  let i = 0, j = 0
  function push(x: number, y: number) {
    const left = x < 0 ? undefined : { number: x + 1, text: a[x] }
    const right = y < 0 ? undefined : { number: y + 1, text: b[y] }
    const status = !left ? 'added' : !right ? 'removed' : left.text === right.text ? 'same' : 'changed'
    counts[status]++
    rows.push({ left, right, status })
  }
  const pairs = matches(a, b)
  pairs.push([a.length, b.length])
  for (const [x, y] of pairs) {
    while (i < x || j < y) push(i < x ? i++ : -1, j < y ? j++ : -1)
    if (x < a.length) push(i++, j++)
  }
  return { rows, counts }
}

// Mark the changed span without splitting surrogate pairs in the UI.
export function changedText(value: string, other: string) {
  const a = Array.from(value), b = Array.from(other)
  let start = 0, tail = 0
  const common = Math.min(a.length, b.length)
  while (start < common && a[start] === b[start]) start++
  while (tail < common - start && a[a.length - tail - 1] === b[b.length - tail - 1]) tail++
  return [a.slice(0, start).join(''), a.slice(start, a.length - tail).join(''), a.slice(a.length - tail).join('')]
}

export function mergeChapter(content: string, original: string, chapter: NoteSection, target?: NoteSection) {
  const part = original.slice(chapter.start, chapter.end).trimEnd()
  if (!part.trim()) throw new Error('所选章节没有正文。')
  const before = target ? content.slice(0, target.start) : content
  const after = target ? content.slice(target.end) : ''
  const spacer = !before || before.endsWith('\n\n') ? '' : before.endsWith('\n') ? '\n' : '\n\n'
  const start = before.length + spacer.length
  const merged = before + spacer + part + (after ? '\n\n' + after : '')
  if (merged.length > 1_000_000) throw new Error('合并后正文超过 100 万字符，请先精简内容。')
  return { content: merged, start, end: start + part.length }
}

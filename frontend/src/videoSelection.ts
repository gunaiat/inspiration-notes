import { formatTime } from './videoTimeline.js'

export type RangeDraft = [string, string]
export type Segment = [number, number]
export interface SourceChoice {
  mode: string
  version?: number
  fresh?: boolean
  clips: RangeDraft[]
  glossary: string
}
export const initialChoice: SourceChoice = { mode: 'auto', clips: [], glossary: '' }

export function parseTime(value: string) {
  const match = /^(?:(\d{1,2}):)?([0-5]?\d):([0-5]\d)$/.exec(value.trim().replaceAll('：', ':'))
  return match ? Number(match[1] ?? 0) * 3600 + Number(match[2]) * 60 + Number(match[3]) : NaN
}

export function checkClips(clips: RangeDraft[], duration = 0) {
  const ranges: Segment[] = []
  let total = 0, error = ''
  for (const [from, to] of clips) {
    const start = parseTime(from), end = parseTime(to)
    if (!Number.isFinite(start + end)) error = '请用 00:00:00 或 00:00 填写时间。'
    else if (end <= start) error = '结束时间须晚于开始时间。'
    else if (duration && end > duration) error = '请把结束时间设在视频时长内。'
    else if (start < (ranges.at(-1)?.[1] ?? 0)) error = '请按先后顺序填写，区间不能重叠。'
    if (error) break
    ranges.push([start, end])
    total += end - start
  }
  if (clips.length > 10) error = '最多选择 10 个区间。'
  else if (total > 7200) error = '所选区间合计不能超过 2 小时。'
  return { ranges: error ? [] : ranges, total, error }
}

export function glossaryError(value: string) {
  const seen = new Set<string>()
  for (const line of value.split(/\r?\n/)) {
    if (!line.trim()) continue
    const fields = line.split('=').map(s => s.trim())
    if (fields.length !== 2 || fields.some(s => !s || s.length > 60 || /[\[\]\x00]/.test(s)))
      return '每行填写「原词=正确写法」，每个词最多 60 字，不能包含方括号。'
    if (seen.has(fields[0])) return '重复的原词：' + fields[0]
    seen.add(fields[0])
  }
  return seen.size > 50 ? '一次最多使用 50 条术语。' : ''
}

export function selectionLabel(selection?: string) {
  if (!selection) return ''
  try {
    const clips: Segment[] = JSON.parse(selection)
    return clips.map(([start, end]) => formatTime(start) + ' – ' + formatTime(end)).join('、')
  } catch { return '' }
}

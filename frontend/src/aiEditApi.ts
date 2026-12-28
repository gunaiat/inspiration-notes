import { events } from './aiApi.js'
import type { Note } from './notesApi.js'
import { noteSections } from './noteSections.js'

export const editActions = {
  polish: '优化表达', expand: '扩写内容', shorten: '精简内容', table: '转为表格', list: '转为列表',
  example: '补充案例', explain: '解释概念', correct: '纠正错误', translate: '翻译内容',
  rewrite: '根据原文重写', custom: '自定义要求',
} as const

export type EditAction = keyof typeof editActions
export interface EditRange { start: number; end: number }
interface EditInput {
  note: Pick<Note, 'id' | 'updated_at'> | null
  operation: EditAction
  text: string
  instructions: string
  section: boolean
  sourceVersion?: number
}

// Keep the video provenance and surrounding blank lines outside a whole-note edit.
export function editBody(content: string, range?: EditRange): EditRange {
  const start = range?.start ?? /^视频来源：<[^>\r\n]+>\r?\n/.exec(content)?.[0].length ?? 0
  const raw = content.slice(start, range?.end)
  const text = raw.trim()
  const from = start + raw.length - raw.trimStart().length
  return { start: from, end: from + text.length }
}

// Preserve the exact heading (including Setext syntax) in a chapter replacement,
// even if the model omits it or changes the section level.
export function keepHeading(original: string, suggestion: string) {
  const heading = noteSections(original)[0]
  if (heading?.start !== 0) return suggestion
  const take = (text: string) => /^ {0,3}#{1,6}(?:\s|$)/.test(text) ? 1 : 2
  const title = original.split('\n', take(original)).join('\n')
  const next = noteSections(suggestion)[0]
  const body = next?.start === 0 && (next.level <= heading.level || next.title === heading.title)
    ? suggestion.split('\n').slice(take(suggestion)).join('\n').trimStart() : suggestion
  if (!body.trim()) throw new Error('模型只返回了章节标题，请重试。')
  return title + '\n\n' + body
}

export function applyEdit(content: string, range: EditRange, suggestion: string, insert: boolean) {
  const { start, end } = range
  if (start < 0 || end > content.length || start >= end || !suggestion.trim()) throw new Error('请选择有效的正文。')
  // When inserting, keep the rest of the selected line intact.
  const nextLine = content.indexOf('\n', end)
  const position = insert ? (nextLine === -1 ? content.length : nextLine) : start
  const before = content.slice(0, position) + (insert ? '\n\n' : '')
  const after = content.slice(insert ? position : end)
  const result = before + suggestion + (insert && after && !after.startsWith('\n\n') ? '\n' : '') + after
  if (result.length > 1_000_000) throw new Error('应用后正文将超过 100 万字符，请精简后重试。')
  return { content: result, selection: { start: before.length, end: before.length + suggestion.length } }
}

const conflicts: Record<string, string> = {
  'Account changed': '登录账号已变化，请先保留草稿再刷新页面。',
  'Model changed': '模型设置已变化，请确认当前模型后重试。',
  'Chat in progress': '这篇笔记已有修改正在生成，请稍后再试。',
  'Source changed': '原文字幕已有更新，请重新打开笔记再试。',
}
const errors: Record<number, string> = {
  401: '登录已失效，请保留草稿后重新登录。', 403: '请从本机访问 AI 编辑。',
  404: '这篇笔记已被删除，请先保留草稿。', 409: '笔记已在其他页面修改，请保留草稿并重新打开笔记。',
  422: '请检查选段长度、原文和编辑要求。', 429: '账号的 AI 额度已用完。', 503: '模型不可用，请检查模型设置。',
}

export async function suggestEdit(account: string, input: EditInput, modelVersion: number,
  signal: AbortSignal, preview: (text: string) => void) {
  signal.throwIfAborted()
  const { operation, text, note, section, sourceVersion } = input
  const instructions = input.instructions.trim()
  if (!text.trim() || Array.from(text).length > 12_000) throw new Error('每次请选择 1 至 12,000 字。')
  if (operation === 'custom' && !instructions) throw new Error('请填写自定义编辑要求。')
  if (operation === 'rewrite' && (!note || sourceVersion == null)) throw new Error('当前笔记没有可用的原文字幕。')
  const response = await fetch('/api/ai/edit', {
    method: 'POST', signal, credentials: 'same-origin', cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-Expected-Account': account, 'X-Expected-Model-Version': String(modelVersion) },
    body: JSON.stringify({ operation, text, instructions, section, note_id: note?.id, expected_updated_at: note?.updated_at,
      expected_source_version: operation === 'rewrite' ? sourceVersion : undefined }),
  }).catch(() => {
    signal.throwIfAborted()
    throw new Error('无法连接 AI 编辑服务，请检查网络。')
  })
  signal.throwIfAborted()
  if (!response.ok) {
    const detail = (await response.json().catch(() => null))?.detail
    if (response.status === 409 && Object.hasOwn(conflicts, detail)) throw new Error(conflicts[detail])
    throw new Error(errors[response.status] ?? 'AI 编辑暂时不可用，请稍后重试。')
  }
  if (!response.body || response.headers.get('Content-Type')?.split(';')[0].trim() !== 'application/x-ndjson') {
    void response.body?.cancel().catch(() => {})
    throw new Error('AI 编辑响应格式无效。')
  }
  let output = ''
  for await (const event of events(response.body, signal)) {
    signal.throwIfAborted()
    if (event.type === 'delta' && typeof event.text === 'string') {
      output += event.text
      if (output.length > 64_000) throw new Error('生成内容过长，请缩短选段后重试。')
      preview(output)
    } else if (event.type === 'done' && typeof event.model === 'string' && event.model.trim() && output.trim()) {
      const result = output.trim().replace(/\r\n?/g, '\n')
      return section ? keepHeading(text, result) : result
    } else if (event.type === 'error' && typeof event.message === 'string'
        && event.message.length <= 300 && /[\u3400-\u9fff]/.test(event.message)) {
      throw new Error(event.message)
    } else throw new Error('未收到有效的修改建议，请重试。')
  }
  throw new Error('生成中断，未收到完整修改。原草稿保持不变。')
}

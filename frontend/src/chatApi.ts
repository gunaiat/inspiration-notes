import { events } from './aiApi.js'
import type { Note } from './notesApi.js'

export interface Citation {
  id: number
  kind: 'note' | 'transcript'
  text: string
  seconds: number | null
}

export interface Turn {
  id: string
  question: string
  selection: string
  answer: string
  model: string
  created_at: string
  citations: Citation[]
}

export interface ChatInput {
  question: string
  selection: string
}

function isCitation(item: unknown): item is Citation {
  if (!item || typeof item !== 'object') return false
  const ref = item as Partial<Citation>
  return typeof ref.id === 'number' && ref.id > 0 && Number.isSafeInteger(ref.id) && (ref.kind === 'note' || ref.kind === 'transcript')
    && typeof ref.text === 'string' && (ref.seconds === null || (typeof ref.seconds === 'number' && ref.seconds >= 0))
}

function isTurn(item: unknown): item is Turn {
  if (!item || typeof item !== 'object') return false
  const turn = item as Record<string, unknown>
  return ['id', 'question', 'model', 'created_at'].every(key => typeof turn[key] === 'string' && !!turn[key].trim())
    && typeof turn.selection === 'string' && typeof turn.answer === 'string' && !!turn.answer.trim()
    && Array.isArray(turn.citations) && turn.citations.every(isCitation)
}

const errors: Record<number, string> = {
  401: '登录已失效，请重新登录。',
  403: '当前访问环境不允许问答，请确认账号和访问地址。',
  404: '笔记已删除或问答服务不可用，请刷新页面。',
  413: '问题或选中的内容过长，请缩短后重试。',
  422: '问题最多 2,000 字，选中的文字最多 4,000 字。',
  429: '已达到 AI 调用上限，请联系管理员调整额度。',
  503: '无法使用当前模型，请检查模型设置。',
}
const conflicts: Record<string, string> = {
  'Account changed': '当前账号已切换，请刷新页面。',
  'Note changed': '笔记或字幕已在其他页面修改，请重新打开后提问。',
  'Model changed': '模型设置已变更，请核对当前模型后再发送。',
  'Chat in progress': '这篇笔记有其他回答正在生成，请稍后重试。',
}

async function request(account: string, id: string, signal: AbortSignal, method: 'GET' | 'POST' | 'DELETE',
  body?: string, modelVersion?: number) {
  signal.throwIfAborted()
  const headers = new Headers({ 'X-Expected-Account': account })
  if (body) headers.set('Content-Type', 'application/json')
  if (modelVersion !== undefined) headers.set('X-Expected-Model-Version', String(modelVersion))
  const response = await fetch('/api/notes/' + encodeURIComponent(id) + '/chat', {
    method, headers, body, signal, cache: 'no-store', credentials: 'same-origin',
  }).catch(() => {
    signal.throwIfAborted()
    throw new Error('无法连接问答服务，请检查网络。')
  })
  signal.throwIfAborted()
  if (!response.ok) {
    const details = await response.json().catch(() => null)
    if (response.status === 422 && details?.detail === '请先补充并保存笔记正文，再发起问答。') throw new Error(details.detail)
    const conflict = response.status === 409 && typeof details?.detail === 'string' && Object.hasOwn(conflicts, details.detail)
    throw new Error(conflict ? conflicts[details.detail] : errors[response.status] ?? '问答服务暂时不可用，请稍后重试。')
  }
  return response
}

export const chatApi = {
  async history(account: string, id: string, signal: AbortSignal): Promise<Turn[]> {
    const response = await request(account, id, signal, 'GET')
    const items: unknown = await response.json().catch(() => null)
    signal.throwIfAborted()
    if (!Array.isArray(items) || !items.every(isTurn)) throw new Error('问答记录格式无效，请重新加载。')
    return items
  },

  async clear(account: string, id: string, signal: AbortSignal) {
    await request(account, id, signal, 'DELETE')
  },

  async ask(account: string, note: Pick<Note, 'id' | 'updated_at'>, input: ChatInput, modelVersion: number,
    signal: AbortSignal, onDelta: (text: string) => void, sourceVersion?: number): Promise<Turn> {
    const body = JSON.stringify({
      question: input.question.trim(), selection: input.selection, expected_updated_at: note.updated_at,
      expected_source_version: sourceVersion,
    })
    const response = await request(account, note.id, signal, 'POST', body, modelVersion)
    const mime = response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase()
    if (!response.body || mime !== 'application/x-ndjson') {
      void response.body?.cancel().catch(() => {})
      throw new Error('问答响应格式无效，请稍后重试。')
    }
    for await (const event of events(response.body, signal)) {
      signal.throwIfAborted()
      if (event.type === 'delta' && typeof event.text === 'string') {
        onDelta(event.text)
      } else if (event.type === 'done' && isTurn(event.turn)) {
        return event.turn
      } else if (event.type === 'error' && typeof event.message === 'string'
        && event.message.length <= 300 && /[\u3400-\u9fff]/.test(event.message)) {
        throw new Error(event.message)
      } else {
        throw new Error('问答响应格式无效，请稍后重试。')
      }
    }
    throw new Error('连接中断，未收到完整回答。请先刷新记录，避免重复提问。')
  },
}

// Keep the question and evidence as plain text even when they contain Markdown.
const plain = (text: string) => text.replace(/\s+/g, ' ').trim().replace(/[\\*_~\x60\[\]<>|#]/g, '\\$&')

export function answerSnippet(turn: Turn) {
  const evidence = turn.citations.map(ref =>
    '> [' + ref.id + '] ' + (ref.kind === 'note' ? '笔记' : '原文') + '　' + plain(ref.text))
  return ['**提问**　' + plain(turn.question), turn.selection ? '> ' + plain(turn.selection) : '',
    turn.answer.trim(), ...evidence].filter(Boolean).join('\n\n')
}

export function appendAnswer(content: string, turn: Turn) {
  const snippet = answerSnippet(turn)
  if (content.includes(snippet)) return content
  const updated = content + (content ? '\n\n' : '') + snippet
  if (updated.length > 1_000_000) throw new Error('添加后将超过笔记字数上限，请精简正文后重试。')
  return updated
}

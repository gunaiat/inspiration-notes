import { events } from './aiApi.js'
import type { NoteInput } from './notesApi.js'

export interface Scope { folderId?: string; noteIds?: string[] }
export interface NoteRef { id: string; title: string }
const modelIssues = {
  missing: '向量模型未安装',
  corrupt: '向量模型文件损坏',
  runtime_missing: '缺少向量模型运行依赖',
  runtime_error: '向量模型运行出错',
  disabled: '语义检索已关闭',
}
export interface IndexStatus {
  status: 'ready' | 'indexing' | 'unavailable' | 'failed' | 'empty'
  total: number
  ready: number
  failed: number
  model: string
  model_status?: 'ready' | keyof typeof modelIssues
  semantic_limit?: number
  message: string
}

export function indexDescription(index: IndexStatus): string {
  const { status, total, ready, failed, model_status, semantic_limit, message } = index
  switch (status) {
    case 'ready':
      return semantic_limit !== undefined && total > semantic_limit
        ? `全库已索引 ${total} 个片段 · 检索范围超过 ${semantic_limit} 个片段时仅用关键词检索`
        : `语义索引已就绪 · ${total} 个片段`
    case 'indexing': return `正在建立语义索引 · ${ready} / ${total} 个片段`
    case 'failed': return `${failed} / ${total} 个片段索引失败，相关范围暂用关键词检索。`
    case 'unavailable': {
      const reason = model_status && model_status !== 'ready' ? modelIssues[model_status] : '语义索引暂不可用'
      return message.trim() || `${reason}，已切换到关键词检索。`
    }
    case 'empty': return ''
  }
}

interface Retrieval {
  mode?: 'hybrid' | 'keyword' | null
  message?: string | null
}
export interface Passage {
  id: number
  note_id: string
  title: string
  kind: 'note' | 'transcript'
  seconds: number | null
  text: string
  match?: 'keyword' | 'semantic' | 'hybrid' | 'sample' | null
}
export interface Search extends Retrieval { total_notes: number; results: Passage[] }
export interface Conversation {
  id: string
  title: string
  folder_id: string | null
  note_ids: string[]
  updated_at: string
}
export interface Answer extends Retrieval {
  id: string
  question: string
  answer: string
  model: string
  created_at: string
  citations: Passage[]
}

export function record(x: unknown): x is Record<string, unknown> {
  return x !== null && typeof x === 'object' && !Array.isArray(x)
}
export function nonempty(x: unknown): x is string { return typeof x === 'string' && !!x.trim() }
export function isRef(x: unknown): x is NoteRef { return record(x) && nonempty(x.id) && nonempty(x.title) }
export function isPassage(x: unknown): x is Passage {
  return record(x) && typeof x.id === 'number' && x.id > 0 && Number.isSafeInteger(x.id)
    && nonempty(x.note_id) && nonempty(x.title) && nonempty(x.text)
    && (x.kind === 'note' || x.kind === 'transcript')
    && (x.match == null || x.match === 'keyword' || x.match === 'semantic' || x.match === 'hybrid' || x.match === 'sample')
    && (x.seconds === null || (typeof x.seconds === 'number' && x.seconds >= 0 && Number.isSafeInteger(x.seconds)))
}
function count(x: unknown): x is number { return typeof x === 'number' && Number.isSafeInteger(x) && x >= 0 }
function isIndexStatus(x: unknown): x is IndexStatus {
  return record(x) && typeof x.status === 'string'
    && ['ready', 'indexing', 'unavailable', 'failed', 'empty'].includes(x.status)
    && count(x.total) && count(x.ready) && count(x.failed) && x.ready + x.failed <= x.total
    && (x.status !== 'ready' || x.ready === x.total) && (x.status !== 'empty' || x.total === 0)
    && (x.model_status === undefined || x.model_status === 'ready'
      || (typeof x.model_status === 'string' && Object.hasOwn(modelIssues, x.model_status)))
    && (x.semantic_limit === undefined || (count(x.semantic_limit) && x.semantic_limit > 0))
    && typeof x.model === 'string' && typeof x.message === 'string'
}
function isRetrieval(x: Record<string, unknown>): boolean {
  return (x.mode == null || x.mode === 'keyword' || x.mode === 'hybrid')
    && (x.message == null || typeof x.message === 'string')
}
function isSearch(x: unknown): x is Search {
  return record(x) && isRetrieval(x) && count(x.total_notes)
    && Array.isArray(x.results) && x.results.every(isPassage)
}
function isSession(x: unknown): x is Conversation {
  return record(x) && isRef(x) && nonempty(x.updated_at)
    && (x.folder_id === null || nonempty(x.folder_id)) && Array.isArray(x.note_ids) && x.note_ids.every(nonempty)
    && !(x.folder_id && x.note_ids.length)
}
function isAnswer(x: unknown): x is Answer {
  return record(x) && isRetrieval(x) && nonempty(x.id) && nonempty(x.model) && nonempty(x.created_at)
    && nonempty(x.question) && nonempty(x.answer) && Array.isArray(x.citations) && x.citations.every(isPassage)
}

export function sessionScope(item: Conversation): Scope {
  if (item.folder_id) return { folderId: item.folder_id }
  return item.note_ids.length ? { noteIds: item.note_ids } : {}
}
function query(scope: Scope, question: string) {
  if (scope.noteIds && (!scope.noteIds.length || scope.noteIds.length > 100 || scope.folderId !== undefined
    || !scope.noteIds.every(nonempty) || new Set(scope.noteIds).size !== scope.noteIds.length)) {
    throw new Error('请选择 1 至 100 篇不同的笔记。')
  }
  if (scope.folderId !== undefined && !nonempty(scope.folderId)) throw new Error('请选择有效的文件夹。')
  return { question: question.trim(), folder_id: scope.folderId, note_ids: scope.noteIds }
}

const errors: Record<number, string> = {
  401: '登录已失效，请重新登录。', 403: '请从本机访问知识库。',
  404: '笔记、文件夹或对话已删除，请重新选择范围。', 409: '范围发生变化，请重新选择后开始新对话。',
  422: '请检查问题和所选范围。', 429: '已达到账号调用上限。仍可免费检索原文。',
  503: '模型不可用，请检查模型设置。',
}
const conflicts: Record<string, string> = {
  'Account changed': '其他页面已切换账号，请刷新页面。',
  'Already linked': '这两篇笔记已关联，请刷新后查看。',
  'Model changed': '模型设置已更新，请重新检查后再提问。',
  'Chat in progress': '已有回答正在生成，请稍后再试。',
  'Scope changed': '本轮对话使用的笔记或范围已变化，请开始新对话。',
}
const invalid = '知识库返回的数据不完整，请刷新后重试。'
function safeMessage(value: unknown): value is string {
  return typeof value === 'string' && value.length <= 300 && /[\u3400-\u9fff]/.test(value)
}
export async function request(account: string, path: string, signal: AbortSignal, method = 'GET', input?: object, version?: number) {
  signal.throwIfAborted()
  const headers = new Headers({ 'X-Expected-Account': account })
  if (input) headers.set('Content-Type', 'application/json')
  if (version !== undefined) headers.set('X-Expected-Model-Version', String(version))
  const response = await fetch('/api/knowledge' + path, {
    method, headers, signal, body: input && JSON.stringify(input), cache: 'no-store', credentials: 'same-origin',
  }).catch(() => {
    signal.throwIfAborted()
    throw new Error('无法连接知识库，请检查本机服务。')
  })
  signal.throwIfAborted()
  if (!response.ok) {
    const message = (await response.json().catch(() => null))?.detail
    if (response.status === 409 && Object.hasOwn(conflicts, message)) throw new Error(conflicts[message])
    if (response.status === 503 && message === '本机 SQLite 未启用 FTS5，请使用支持全文检索的 Python。') throw new Error(message)
    if (response.status === 422 && safeMessage(message)) throw new Error(message)
    throw new Error(errors[response.status] ?? '知识库暂时不可用，请稍后再试。')
  }
  return response
}

async function list<T>(account: string, path: string, signal: AbortSignal, valid: (x: unknown) => x is T): Promise<T[]> {
  const data: unknown = await (await request(account, path, signal)).json().catch(() => null)
  signal.throwIfAborted()
  if (!Array.isArray(data) || !data.every(valid)) throw new Error(invalid)
  return data
}

export const knowledgeApi = {
  async index(account: string, signal: AbortSignal, retry = false): Promise<IndexStatus> {
    const response = await request(account, retry ? '/index/retry' : '/index', signal, retry ? 'POST' : 'GET')
    const data: unknown = await response.json().catch(() => null)
    signal.throwIfAborted()
    if (!isIndexStatus(data)) throw new Error(invalid)
    return data
  },
  catalog: (account: string, signal: AbortSignal) => list(account, '/catalog', signal, isRef),
  sessions: (account: string, signal: AbortSignal) => list(account, '/sessions', signal, isSession),
  history: (account: string, id: string, signal: AbortSignal) =>
    list(account, '/sessions/' + encodeURIComponent(id), signal, isAnswer),
  async remove(account: string, id: string, signal: AbortSignal) {
    await request(account, '/sessions/' + encodeURIComponent(id), signal, 'DELETE')
  },
  async search(account: string, scope: Scope, question: string, signal: AbortSignal): Promise<Search> {
    const response = await request(account, '/search', signal, 'POST', query(scope, question))
    const data = await response.json().catch(() => null)
    signal.throwIfAborted()
    if (!isSearch(data)) throw new Error(invalid)
    return data
  },
  async ask(account: string, scope: Scope, question: string, current: string | undefined, version: number,
    signal: AbortSignal, onText: (delta: string) => void) {
    const body = { ...query(scope, question), session_id: current }
    const response = await request(account, '/ask', signal, 'POST', body, version)
    if (!response.body || response.headers.get('Content-Type')?.split(';')[0].trim() !== 'application/x-ndjson') {
      void response.body?.cancel().catch(() => {})
      throw new Error(invalid)
    }
    for await (const event of events(response.body, signal)) {
      signal.throwIfAborted()
      if (event.type === 'delta' && typeof event.text === 'string') onText(event.text)
      else if (event.type === 'done' && isSession(event.session) && isAnswer(event.turn)
        && (!current || event.session.id === current)) return { session: event.session, turn: event.turn }
      else if (event.type === 'error' && safeMessage(event.message)) throw new Error(event.message)
      else throw new Error(invalid)
    }
    throw new Error('回答中断。请先查看历史对话，避免重复提问。')
  },
}

const plain = (s: string) => s.replace(/\s+/g, ' ').trim().replace(/[\\*_~\x60\[\]<>|#]/g, '\\$&')
export function answerNote(turn: Answer): NoteInput {
  const title = Array.from(turn.question.replace(/\s+/g, ' ').trim()).slice(0, 80).join('')
  const references = turn.citations.map(p => '> [' + p.id + '] **' + plain(p.title) + '** · '
    + (p.kind === 'transcript' ? '字幕' : '笔记') + '\n> \n> ' + plain(p.text))
  return {
    title, model: turn.model,
    content: ['**提问**　' + plain(turn.question), turn.answer, ...(references.length ? ['## 引用来源', ...references] : [])].join('\n\n'),
  }
}

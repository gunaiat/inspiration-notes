import type { StudyInput } from './studyApi.js'

export const stages = { new: '新卡片', learning: '学习中', review: '巩固中', mastered: '已掌握' }
export const filters = { all: '全部状态', due: '现在可复习', ...stages }
export const ratings = ['忘记', '困难', '良好', '简单']

export interface Faces { front: string; back: string }
export interface Flashcard extends Faces {
  id: string
  note_id: string | null
  note_title: string | null
  model: string | null
  due: string
  stage: keyof typeof stages
  reviews: number
  revision: number
}

export interface Stats {
  total: number
  ready: number
  due_today: number
  next_due: string | null
  mastered: number
  week: { date: string; reviews: number }[]
}

export interface Board {
  stats: Stats
  cards: Flashcard[]
  matched: number
  page: number
  page_size: number
}

export interface QueueItem { card: Flashcard; intervals: number[] }
export interface Search { query: string; stage: keyof typeof filters; page: number }

export function reviewDelay(seconds: number) {
  if (seconds >= 86400) return Math.round(seconds / 86400) + ' 天'
  if (seconds >= 3600) return Math.round(seconds / 3600) + ' 小时'
  const minutes = Math.floor(seconds / 60)
  return [minutes && minutes + ' 分钟', seconds % 60 && seconds % 60 + ' 秒'].filter(Boolean).join(' ')
}

const count = (n: number) => Number.isSafeInteger(n) && n >= 0
const instant = (stamp: string) => typeof stamp === 'string' && Number.isFinite(Date.parse(stamp))

function card(value: unknown): value is Flashcard {
  const c = value as Flashcard
  return !!c && [c.id, c.front, c.back].every(s => typeof s === 'string' && s.length > 0)
    && [c.note_id, c.note_title, c.model].every(s => s === null || typeof s === 'string')
    && Object.hasOwn(stages, c.stage) && instant(c.due) && count(c.reviews) && count(c.revision)
}

function board(value: unknown): value is Board {
  const b = value as Board
  const stats = b?.stats
  return !!stats && [stats.total, stats.ready, stats.due_today, stats.mastered, b.matched, b.page, b.page_size].every(count)
    && stats.total >= stats.due_today && stats.due_today >= stats.ready && stats.total >= stats.mastered
    && b.page >= 1 && b.page_size > 0 && (stats.next_due === null || instant(stats.next_due))
    && Array.isArray(stats.week) && stats.week.length === 7 && stats.week.every(d => d && instant(d.date) && count(d.reviews))
    && Array.isArray(b.cards) && b.cards.every(card)
}

function next(value: unknown): value is QueueItem | null {
  const item = value as QueueItem
  return value === null || (card(item?.card) && Array.isArray(item.intervals) && item.intervals.length === 4
    && item.intervals.every(n => count(n) && n > 0))
}

async function request<T>(account: string, path: string, method: string, valid: (v: unknown) => v is T,
  body?: object, signal?: AbortSignal, version?: number): Promise<T> {
  signal?.throwIfAborted()
  const headers = new Headers({ 'X-Expected-Account': account })
  if (body) headers.set('Content-Type', 'application/json')
  if (version !== undefined) headers.set('X-Expected-Model-Version', String(version))
  const response = await fetch('/api/flashcards' + path, {
    method, headers, signal, credentials: 'same-origin', cache: 'no-store', body: body && JSON.stringify(body),
  }).catch(() => {
    signal?.throwIfAborted()
    throw new Error('无法连接卡片服务，请刷新确认操作结果。')
  })
  const data = response.status === 204 ? undefined : await response.json().catch(() => undefined)
  signal?.throwIfAborted()
  if (!response.ok) {
    if (response.status === 401 || data?.detail === 'Account changed') throw new Error('登录状态已变化，请刷新页面。')
    if (data?.detail === 'Model changed') throw new Error('模型已更新，请刷新后重新选择。')
    if (typeof data?.detail === 'string' && /[\u3400-\u9fff]/.test(data.detail)) throw new Error(data.detail)
    throw new Error('卡片操作失败，请重新加载后再试。')
  }
  if (!valid(data)) throw new Error('卡片数据不完整，请刷新确认。')
  return data
}

const path = (item: Flashcard) => '/' + encodeURIComponent(item.id)

export const flashcardsApi = {
  search: (account: string, params: Search, signal: AbortSignal) =>
    request(account, '/search', 'POST', board, params, signal),
  next: (account: string, signal: AbortSignal) => request(account, '/next', 'GET', next, undefined, signal),
  create: (account: string, faces: Faces, noteId?: string) =>
    request(account, '', 'POST', card, { ...faces, note_id: noteId || undefined }),
  generate: (account: string, input: StudyInput, version: number, signal: AbortSignal) =>
    request(account, '/generate', 'POST', (data): data is Flashcard[] =>
      Array.isArray(data) && data.length === input.count && data.every(card), input, signal, version),
  edit: (account: string, item: Flashcard, faces: Faces) =>
    request(account, path(item), 'PUT', card, { ...faces, revision: item.revision }),
  rate: (account: string, item: Flashcard, rating: number) =>
    request(account, path(item) + '/review', 'POST', card, { revision: item.revision, rating }),
  remove: (account: string, item: Flashcard) =>
    request(account, path(item) + '?revision=' + item.revision, 'DELETE', (data): data is undefined => data === undefined),
}
